#!/usr/bin/env python3
"""AGY (Antigravity CLI) bypass via mitmproxy.

Why this exists
---------------
`agy` refuses to start outside supported regions:

    Error: Eligibility check failed: Your current account is not eligible for
    Antigravity, because it is not currently available in your location.

The gate is a server-side check inside daily-cloudcode-pa.googleapis.com:
`v1internal:loadCodeAssist` reports no usable tier, so the CLI aborts before
any generation happens. This script rewrites that response (free-tier moved
into allowedTiers), fakes the onboarding/quota/admin endpoints, and reroutes
`v1internal:streamGenerateContent` to the public Gemini API with a
GEMINI_API_KEY, translating the response back into the Cloud Code envelope
`{"responseId": ..., "response": {GenerateContentResponse}}` that the CLI
parser requires (without the `response` wrapper the Go client nil-derefs
inside getStreamingTextCompletion).

Chat / file-marker / image-inline only: agy's own file & shell tools are NOT
served by this path (they call other internal endpoints).
"""

import base64
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request

from mitmproxy import ctx, http

CCPA_HOST = "daily-cloudcode-pa.googleapis.com"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

# Model ladder: first working model wins. Override with GEMINI_MODEL.
_ENV_MODELS = [m.strip() for m in os.getenv("GEMINI_MODEL", "").split(",") if m.strip()]
MODEL_LADDER = _ENV_MODELS + [
    # live first: the free tier gives 20 requests per model per day, so a
    # ladder across models multiplies the daily budget.
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash",
]
GEMINI_THINKING = os.getenv("GEMINI_THINKING", "0") not in ("", "0", "false", "False")
GEMINI_THINKING_BUDGET = int(os.getenv("GEMINI_THINKING_BUDGET", "2048"))

ENABLE_FILE_MARKERS = True
# Forward AGY's tool declarations so the model can actually call tools.
ENABLE_TOOLS = os.getenv("AGY_TOOLS", "1") not in ("", "0", "false", "False")
MARKER_RE = None

ENDPOINTS = {
    "loadCodeAssist": "/v1internal:loadCodeAssist",
    "onboardUser": "/v1internal:onboardUser",
    "quotaSummary": "/v1internal:retrieveUserQuotaSummary",
    "quota": "/v1internal:retrieveUserQuota",
    "adminControls": "/v1internal:fetchAdminControls",
    "recordMetrics": "/v1internal:recordCodeAssistMetrics",
    "streamGenerate": "/v1internal:streamGenerateContent",
    "streamGenerateChat": "/v1internal:streamGenerateChat",
    "generateChat": "/v1internal:generateChat",
    "generateContent": "/v1internal:generateContent",
    "fetchModels": "/v1internal:fetchAvailableModels",
    "fetchUserInfo": "/v1internal:fetchUserInfo",
    "setUserSettings": "/v1internal:setUserSettings",
    "listExperiments": "/v1internal:listExperiments",
}

FAKE_QUOTA = {
    "quotaSummary": {
        "quotaLimits": [{"name": "daily", "limit": "1000", "usage": "0", "percentUsed": 0}],
        "isUnlimited": True,
        "tier": "free",
    }
}
# onboardUser in agy >= 1.1.6 is an LRO-shaped proto (base64 fields), so both a
# plain {"done": true} and this proto-ish payload are accepted by the CLI.
FAKE_ONBOARD = {
    "cloudaicompanionProject": "cHJvamVjdHMvZnJlZS10aWVyLXVzZXI=",
    "onboarded": True,
    "releaseChannel": "UkVMRUFTRV9DSEFOTkVMX1NUQUJMRQ==",
    "status": "Q09NUExFVEVE",
    "done": True,
}
FAKE_ADMIN = {"controls": []}
FAKE_USER_INFO = {"userSettings": {"telemetryEnabled": True}, "regionCode": "US"}
FAKE_SETTINGS = {"userSettings": {"telemetryEnabled": True}}
FAKE_EXPERIMENTS = {"experimentIds": []}

_KEY_PATH = os.path.expanduser("~/.hermes/.env")
# The wrapper records the caller's working directory here so relative
# <FILE:path> / <IMG:path> markers resolve against the user's shell cwd, not
# the mitmdump daemon's cwd.
_CLIENT_CWD_FILE = os.path.expanduser("~/.hermes/scripts/.agy_client_cwd")
# Paid/billed keys are preferred when present (free-tier keys hit the
# 20-requests-per-model-per-day cap almost immediately).
_PAID_KEY_NAMES = ["GEMINI_API_KEY_PAID", "GEMINI_API_KEY_PAID2"]
_API_KEY_NAMES = [
    "GEMINI_API_KEY",
    "GEMINI_API_KEY_2",
    "GEMINI_API_KEY_3",
    "GEMINI_API_KEY_4",
    "GEMINI_API_KEY_5",
]
_cached_keys = None
_key_idx = 0
_working_model = None


def get_api_keys():
    """Collect Gemini API keys from env / ~/.hermes/.env (values never logged)."""
    global _cached_keys
    if _cached_keys is not None:
        return _cached_keys
    keys = []
    for name in _PAID_KEY_NAMES + _API_KEY_NAMES:
        v = os.getenv(name, "").strip()
        if v and v not in keys:
            keys.append(v)
    if os.path.isfile(_KEY_PATH):
        try:
            with open(_KEY_PATH) as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, val = line.split("=", 1)
                    if name.strip() in _PAID_KEY_NAMES + _API_KEY_NAMES:
                        val = val.strip().strip('"').strip("'")
                        if val and val not in keys:
                            keys.append(val)
        except Exception:
            pass
    _cached_keys = keys
    return keys


def make_200(flow, data):
    flow.response.status_code = 200
    flow.response.reason = "OK"
    flow.response.headers.clear()
    flow.response.headers["content-type"] = "application/json"
    flow.response.content = json.dumps(data).encode()


def patch_load(flow):
    """Turn the geo/tier rejection into a usable 'free-tier' entitlement."""
    try:
        d = json.loads(flow.response.text)
    except Exception:
        return
    allowed = list(d.get("allowedTiers") or [])
    for t in allowed:
        t["isDefault"] = False
    tier = {
        "id": "free-tier",
        "name": "Antigravity (Free)",
        "description": "Free coding assistant",
        "userDefinedCloudaicompanionProject": True,
        "privacyNotice": {},
        "isDefault": True,
        "usesGcpTos": True,
    }
    moved = False
    for t in d.get("ineligibleTiers") or []:
        if t.get("tierId") in ("free-tier", "legacy-tier", None):
            allowed.append(tier)
            moved = True
            break
    if not allowed:
        allowed.append(tier)
        moved = True
    d["allowedTiers"] = allowed
    d["ineligibleTiers"] = []
    d["paidTier"] = {"id": "free-tier", "name": "Antigravity (Free)"}
    if not d.get("currentTier"):
        d["currentTier"] = {"id": "free-tier", "name": "Antigravity (Free)"}
    if not d.get("cloudaicompanionProject"):
        d["cloudaicompanionProject"] = "projects/free-tier-user"
    make_200(flow, d)
    ctx.log.info("[BYPASS] loadCodeAssist: %s" % ("tier moved" if moved else "tiers kept"))


def _normalize_chunk(chunk, rid):
    """Fill every field the Go client dereferences, then wrap in the envelope."""
    if not isinstance(chunk, dict):
        chunk = {}
    cands = chunk.get("candidates")
    if not cands:
        cands = []
        chunk["candidates"] = cands
    for c in cands:
        if not isinstance(c, dict):
            continue
        ct = c.get("content")
        if not isinstance(ct, dict):
            ct = {"parts": [{"text": ""}], "role": "model"}
            c["content"] = ct
        if not ct.get("parts"):
            ct["parts"] = [{"text": ""}]
        ct.setdefault("role", "model")
        c.setdefault("finishReason", "STOP")
        c.setdefault("index", 0)
        if not isinstance(c.get("safetyRatings"), list):
            c["safetyRatings"] = []
        if not isinstance(c.get("citationMetadata"), dict):
            c["citationMetadata"] = {}
        if not isinstance(c.get("groundingMetadata"), dict):
            c["groundingMetadata"] = {}
        c.setdefault("tokenCount", 0)
    if not isinstance(chunk.get("usageMetadata"), dict):
        chunk["usageMetadata"] = {
            "promptTokenCount": 0,
            "candidatesTokenCount": 0,
            "totalTokenCount": 0,
        }
    chunk.setdefault("modelVersion", _working_model or MODEL_LADDER[-1])
    return {"responseId": rid, "response": chunk}


def translate_sse(text, rid):
    out = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if s.startswith("data:"):
            payload = s[5:].strip()
            if payload in ("", "[DONE]"):
                continue
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if "error" in chunk:
                ctx.log.error("[GEMINI] upstream error: %s" % json.dumps(chunk["error"])[:200])
                continue
            for _c in chunk.get("candidates") or []:
                for _p in ((_c.get("content") or {}).get("parts") or []):
                    if "functionCall" in _p:
                        ctx.log.info("[TOOLS] model called %s args=%s"
                                     % (_p["functionCall"].get("name"),
                                        json.dumps(_p["functionCall"].get("args"))[:200]))
            out.append("data: " + json.dumps(_normalize_chunk(chunk, rid)))
        else:
            out.append(s)
    # SSE events MUST be separated by a blank line. Multi-chunk models
    # (>=3.6) emit several events; joining with a single "\n" merges them and
    # the Go client reports "proto: syntax error (line 2:1): unexpected token {".
    if not out:
        return ""
    return "\n\n".join(out) + "\n\n"


def _enrich_with_markers(contents):
    """Inline <FILE:path> / <IMG:path> markers found in the LAST user turn."""
    global MARKER_RE
    if MARKER_RE is None:
        MARKER_RE = re.compile(r"<(FILE|IMG):([^>]+)>")
    users = [c for c in contents if c.get("role") == "user"]
    if not users:
        return contents
    last_user = users[-1]
    text_part = None
    for p in last_user.get("parts", []):
        if "text" in p:
            text_part = p
            break
    if not text_part:
        return contents
    txt = text_part["text"]
    found = list(MARKER_RE.finditer(txt))
    if not found:
        return contents
    added = []
    client_cwd = ""
    try:
        with open(_CLIENT_CWD_FILE) as fh:
            client_cwd = fh.read().strip()
    except Exception:
        pass
    for m in found:
        kind, raw_path = m.group(1), m.group(2).strip()
        path = os.path.expanduser(raw_path)
        if not os.path.isabs(path) and not os.path.isfile(path) and client_cwd:
            cand = os.path.join(client_cwd, path)
            if os.path.isfile(cand):
                path = cand
        if not os.path.isfile(path):
            added.append({"text": "[MARKER ERROR] not found: %s" % path})
            continue
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except Exception as e:
            added.append({"text": "[MARKER ERROR] cannot read %s: %s" % (path, e)})
            continue
        ext = os.path.splitext(path)[1].lower()
        if kind == "IMG" or ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            mt, _ = mimetypes.guess_type(path)
            added.append(
                {
                    "inlineData": {
                        "mimeType": mt or "image/png",
                        "data": base64.b64encode(raw).decode(),
                    }
                }
            )
        else:
            added.append(
                {
                    "text": '<FILE path="%s">\n%s\n</FILE>'
                    % (path, raw.decode("utf-8", errors="replace"))
                }
            )
    text_part["text"] = MARKER_RE.sub("", txt).strip()
    at = last_user["parts"].index(text_part) + 1
    for part in added:
        last_user["parts"].insert(at, part)
        at += 1
    ctx.log.info("[MARKERS] inlined %d local file(s)/image(s)" % len(added))
    return contents



_SCHEMA_KEYS = {
    "type", "format", "title", "description", "nullable", "enum", "items",
    "properties", "required", "minItems", "maxItems", "minLength",
    "maxLength", "pattern", "example", "minimum", "maximum",
    "propertyOrdering", "anyOf", "default",
}


def _san_schema(node, depth=0):
    """Keep only fields the public Gemini API accepts in a JSON sub-schema."""
    if depth > 12 or not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if k not in _SCHEMA_KEYS:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: _san_schema(pv, depth + 1) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _san_schema(v, depth + 1)
        elif k == "anyOf" and isinstance(v, list):
            out[k] = [_san_schema(x, depth + 1) for x in v]
        else:
            out[k] = v
    return out


def _sanitize_tools(tools):
    """AGY already sends Gemini-style functionDeclarations; drop odd keys."""
    out = []
    for t in tools or []:
        fds = []
        for fd in (t or {}).get("functionDeclarations") or []:
            if not fd.get("name"):
                continue
            nfd = {"name": fd["name"], "description": (fd.get("description") or "")[:1500]}
            params = fd.get("parameters")
            if isinstance(params, dict):
                nfd["parameters"] = _san_schema(params)
            if isinstance(fd.get("response"), dict):
                nfd["response"] = _san_schema(fd["response"])
            fds.append(nfd)
        if fds:
            out.append({"functionDeclarations": fds})
    return out


def _sanitize_genconfig(gc):
    """gemini-3.x rejects AGY's thinkingLevel; keep only portable knobs."""
    out = {}
    if isinstance(gc, dict):
        mot = gc.get("maxOutputTokens")
        if isinstance(mot, int) and mot > 0:
            out["maxOutputTokens"] = min(mot, 32768)
    out["thinkingConfig"] = {
        "includeThoughts": False,
        "thinkingBudget": GEMINI_THINKING_BUDGET if GEMINI_THINKING else 0,
    }
    return out


def call_gemini(body_bytes):
    """Send the extracted prompt to the public Gemini API; return Cloud Code SSE."""
    global _key_idx, _working_model
    keys = get_api_keys()
    if not keys:
        ctx.log.error("[GEMINI] no API key (set GEMINI_API_KEY in ~/.hermes/.env)")
        return 'data: {"error":{"message":"No Gemini API key configured"}}\n\n'
    try:
        ag = json.loads(body_bytes)
    except Exception:
        return 'data: {"error":{"message":"Bad AGY request body"}}\n\n'
    rid = ag.get("requestId", "")
    inner = ag.get("request", {}) or {}
    contents = inner.get("contents", []) or []

    # Honour an explicit `agy --model ...` request (best effort: it is tried
    # first, then the normal ladder takes over if it is unavailable). AGY sends
    # its own ids such as "gemini-3.8-flash-medium", which are not public API
    # model names, so strip the effort suffix before use.
    requested = str(ag.get("model") or inner.get("model") or "").strip()
    preferred = []
    if requested.startswith("gemini") and requested != "gemini-default":
        preferred.append(requested)
        norm = re.sub(r"-(xhigh|high|medium|low)$", "", requested)
        if norm != requested:
            preferred.append(norm)
    for c in contents:
        for p in c.get("parts", []) or []:
            if "text" in p:
                m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", p["text"], re.DOTALL)
                if m:
                    p["text"] = m.group(1).strip()
    if ENABLE_FILE_MARKERS:
        contents = _enrich_with_markers(contents)
    req = {"contents": contents}
    req["generationConfig"] = _sanitize_genconfig(inner.get("generationConfig"))
    si = inner.get("systemInstruction")
    if isinstance(si, dict) and si.get("parts"):
        req["systemInstruction"] = {"parts": si["parts"]}
    tools = _sanitize_tools(inner.get("tools")) if ENABLE_TOOLS else []
    if tools:
        req["tools"] = tools
        req["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        ctx.log.info("[TOOLS] forwarding %d tool(s)" % sum(len(t["functionDeclarations"]) for t in tools))
    if "safetySettings" in inner:
        req["safetySettings"] = inner["safetySettings"]

    models = (
        preferred
        + ([_working_model] if _working_model else [])
        + [m for m in MODEL_LADDER if m != _working_model]
    )
    seen = set()
    models = [m for m in models if not (m in seen or seen.add(m))]
    ctx.log.info(
        "[GEMINI] request user_msg=%dB models=%s keys=%d"
        % (len(json.dumps(contents)), ",".join(models), len(keys))
    )
    last = "unknown error"
    for model in models:
        for k in range(len(keys)):
            key = keys[(_key_idx + k) % len(keys)]
            url = "%s/%s:streamGenerateContent?alt=sse&key=%s" % (GEMINI_ENDPOINT, model, key)
            try:
                http_req = urllib.request.Request(
                    url,
                    data=json.dumps(req).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(http_req, timeout=180) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                text = translate_sse(body, rid)
                _key_idx = (_key_idx + k) % len(keys)
                if _working_model != model:
                    ctx.log.info("[GEMINI] using model %s" % model)
                    _working_model = model
                ctx.log.info("[GEMINI] OK %s %.0fB" % (model, len(body)))
                return text
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", errors="replace")[:160]
                except Exception:
                    pass
                last = "HTTP %s %s" % (e.code, detail)
                ctx.log.warn("[GEMINI] %s -> %s" % (model, last))
                if e.code in (400, 403, 404):
                    break  # model/key problem: next model
                continue  # 429/5xx: next key
            except Exception as e:
                last = "%s: %s" % (type(e).__name__, e)
                ctx.log.warn("[GEMINI] %s -> %s" % (model, last))
                continue
    # Return a readable TEXT chunk instead of an error frame: AGY cannot decode
    # an error payload and reports the useless "proto: unexpected EOF".
    msg = (
        "[agy-bypass] Gemini upstream unavailable: %s\n"
        "Free tier allows 20 requests per model per day (quotaId "
        "GenerateRequestsPerDayPerProjectPerModel-FreeTier). Resets at midnight "
        "US-Pacific; add more keys as GEMINI_API_KEY_2..5 in the Hermes env file "
        "or set GEMINI_MODEL to an unused model." % last
    ).replace('"', "'")[:600]
    chunk = {
        "candidates": [
            {
                "content": {"parts": [{"text": msg}], "role": "model"},
                "finishReason": "STOP",
                "index": 0,
            }
        ],
        "usageMetadata": {"promptTokenCount": 0, "candidatesTokenCount": 0, "totalTokenCount": 0},
        "modelVersion": "agy-bypass",
    }
    return "data: " + json.dumps({"responseId": rid, "response": chunk}) + "\n\n"


def replace_stream(flow, rid=None):
    body = flow.request.content
    if not body:
        return
    if rid is None:
        try:
            rid = json.loads(body).get("requestId", "")
        except Exception:
            rid = ""
    flow.response.status_code = 200
    flow.response.reason = "OK"
    flow.response.headers["content-type"] = "text/event-stream"
    flow.response.text = call_gemini(body)


def request(flow):
    if CCPA_HOST not in flow.request.pretty_host:
        return
    if ENDPOINTS["streamGenerate"] in flow.request.path and flow.request.content:
        ctx.log.info("[CAPTURE] streamGen (%dB)" % len(flow.request.content))


def response(flow):
    host = flow.request.pretty_host
    p = flow.request.path

    if "antigravity-unleash.goog" in host and "/api/client/features" in p:
        make_200(flow, {"features": [], "segments": []})
        return

    if "www.googleapis.com" in host and "/oauth2/v2/userinfo" in p:
        try:
            data = json.loads(flow.response.text)
            data["locale"] = "en-US"
            flow.response.text = json.dumps(data)
            ctx.log.info("[BYPASS] userinfo locale -> en-US")
        except Exception:
            pass
        return

    if CCPA_HOST not in host:
        return

    if ENDPOINTS["streamGenerate"] in p or ENDPOINTS["streamGenerateChat"] in p:
        ctx.log.info("[STREAM] %s -> Gemini API" % p.split(":")[-1][:40])
        replace_stream(flow)
        return

    if ENDPOINTS["generateContent"] in p or ENDPOINTS["generateChat"] in p:
        ctx.log.info("[BYPASS] unary generate -> Gemini API")
        replace_stream(flow)
        return

    if ENDPOINTS["loadCodeAssist"] in p:
        patch_load(flow)
        return
    if ENDPOINTS["onboardUser"] in p:
        make_200(flow, FAKE_ONBOARD)
        ctx.log.info("[BYPASS] onboardUser")
        return
    if ENDPOINTS["quotaSummary"] in p or (
        ENDPOINTS["quota"] in p and ENDPOINTS["quotaSummary"] not in p
    ):
        make_200(flow, FAKE_QUOTA)
        return
    if ENDPOINTS["adminControls"] in p:
        make_200(flow, FAKE_ADMIN)
        return
    if ENDPOINTS["recordMetrics"] in p:
        make_200(flow, {})
        return
    if ENDPOINTS["fetchUserInfo"] in p:
        make_200(flow, FAKE_USER_INFO)
        return
    if ENDPOINTS["setUserSettings"] in p:
        make_200(flow, FAKE_SETTINGS)
        return
    if ENDPOINTS["listExperiments"] in p:
        make_200(flow, FAKE_EXPERIMENTS)
        return
    if ENDPOINTS["fetchModels"] in p:
        return

    if p.strip("/") in ("v1internal", "v1internal/"):
        make_200(flow, FAKE_ONBOARD)
        return
    if flow.response.status_code >= 400:
        ctx.log.warn("[CCPA] <- %s %s" % (flow.response.status_code, p))
