# AGY region bypass (mitmproxy) — run the Antigravity CLI anywhere

`agy` refuses to start outside its supported regions:

```
Error: Eligibility check failed: Your current account is not eligible for
Antigravity, because it is not currently available in your location.
```

This directory contains a local mitmproxy addon that defeats that gate and
serves inference from a public Gemini API key, so the CLI (chat, file context,
multi-turn and **agentic tool use**) works on any host.

## How it works

Everything is HTTP to `daily-cloudcode-pa.googleapis.com` (Cloud Code / Code
Assist backend). The addon rewrites the responses:

| Endpoint | Treatment |
|---|---|
| `v1internal:loadCodeAssist` | real response rewritten: `free-tier` moved out of `ineligibleTiers` into `allowedTiers` (`isDefault:true`), `ineligibleTiers` emptied, `paidTier` / `currentTier` / `cloudaicompanionProject` filled. **This is the eligibility gate.** |
| `retrieveUserQuotaSummary`, `retrieveUserQuota` | fake unlimited free quota |
| `v1internal:onboardUser` | fake LRO (`onboarded:true`, base64 `status`/`releaseChannel`/project, plus `done:true` for older builds) |
| `fetchAdminControls`, `fetchUserInfo`, `setUserSettings`, `listExperiments`, `recordCodeAssistMetrics`, `/v1internal/` | benign 200s |
| `antigravity-unleash.goog/api/client/features` | empty feature set |
| `www.googleapis.com/oauth2/v2/userinfo` | force `locale=en-US` |
| `streamGenerateContent`, `streamGenerateChat`, `generateContent`, `generateChat` | **not forwarded**: `<USER_REQUEST>…</USER_REQUEST>` is extracted and sent to `generativelanguage.googleapis.com/v1beta/models/<model>:streamGenerateContent?alt=sse`, the reply is translated back |

The CLI therefore runs locally with a faked entitlement while inference is
served by a **Gemini API key** (free tier works).

## Response envelope (the crash you must avoid)

Every chunk must be wrapped:

```json
data: {"responseId": "<agy requestId>", "response": { ...GenerateContentResponse... }}
```

Bare `{"candidates": ...}` makes the Go client SIGSEGV
(`getStreamingTextCompletion-range1`, `generation.go:680`) and `agy` exits **2
with no output at all**.

Also fill the fields it dereferences unconditionally: `candidates[]`,
`content.parts`, `content.role`, `finishReason`, `index`, `safetyRatings`,
`citationMetadata`, `groundingMetadata`, `tokenCount`, `usageMetadata`,
`modelVersion`.

## SSE framing trap (silent, model-dependent)

Events **must** be separated by a blank line (`\n\n`). A single `\n` looks fine
on `gemini-2.5-flash` (one chunk) and then fails on multi-chunk models with:

```
decoding CCPA SSE response: proto: syntax error (line 2:1): unexpected token {
```

That message means "the second `data:` line got glued to the first chunk".

## Agentic tool use

AGY ships ten tool declarations in `request.tools` (`read_file`, `run_command`,
`manage_task`, `send_message`, `schedule`, `write_file`, `edit_file`,
`generate_image`, `search_web`, `ask_question`) plus an ~12 KB agentic
`systemInstruction`. The addon forwards `tools` +
`toolConfig.functionCallingConfig.mode=AUTO` + the system instruction and
sanitises JSON-schema keywords the public API rejects (and replaces AGY's
`generationConfig`: `thinkingLevel`, `includeThoughts`).

Without that forwarding the model only *prints* tool intent — e.g.
`tool_code("write_file", path=..., content=...)` or a bash snippet — and nothing
executes. With it, real `functionCall` parts come back and AGY runs the tools
locally across turns. Toggle with `AGY_TOOLS=0`.

Headless runs need `--dangerously-skip-permissions`, otherwise the tool call is
auto-denied ("*a tool required the "write_file" permission that headless mode
cannot prompt for*").

## Quota reality (free tier)

- **20 requests per model per day per project**
  (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`). Each model owns its own
  bucket, so the model ladder multiplies the daily budget.
- An agentic turn costs one request **per tool round** — a small "build a CLI
  with tests" task measured ~72 requests.
- Keys are read from (in order) `GEMINI_API_KEY_PAID`, `GEMINI_API_KEY_PAID2`,
  `GEMINI_API_KEY`, `GEMINI_API_KEY_2..5`; the addon walks the whole
  key × model matrix, so a second Google account doubles the budget.
- Newer accounts hand out `AQ.Ab8…` keys rather than `AIza…`; both work, also as
  a `?key=` query parameter.
- Observed availability: `gemini-3-flash-preview`, `gemini-3.1-flash-lite`,
  `gemini-flash-lite-latest`, `gemini-3.5-flash-lite`, `gemini-4-hydrogen`
  serve; `gemini-3.7/3.8-flash` answer 502/503.
- `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon` are **not offered on the
  free tier at all** — 429 with only `…FreeTier` ids and `quotaValue: null`,
  while `countTokens` returns 200 (models exist, only generation is gated).
  Unlocking them needs Cloud Billing or a Vertex AI service account.
- On total exhaustion the addon returns a readable TEXT chunk naming the quota
  id (error frames make AGY report a useless `proto: unexpected EOF`).

## Install (Linux, systemd user unit)

```bash
pipx install mitmproxy          # or: pip install --user mitmproxy
mkdir -p ~/.hermes/scripts
cp bypass/agy_bypass.py ~/.hermes/scripts/agy_bypass.py
cp bypass/agy ~/.local/bin/agy && chmod +x ~/.local/bin/agy
cp bypass/systemd/agy-bypass-proxy.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now agy-bypass-proxy
grep -q GEMINI_API_KEY ~/.hermes/.env || echo 'GEMINI_API_KEY=…' >> ~/.hermes/.env
```

`agy` (the wrapper) auto-starts the unit, waits for port 8085, exports
`HTTPS_PROXY`/`HTTP_PROXY`/`SSL_CERT_FILE`, records `$PWD` so relative
`<FILE:…>` markers resolve, then execs `agy.real`. `AGY_NO_BYPASS=1` skips the
proxy for one call.

## Verify

```bash
bash bypass/agy-bypass-selftest.sh          # 6 checks: proxy, prompt, markers, -c, image, agentic
python3 bypass/agy-capability-tests.py      # 10 agentic/file-I/O cases, verified on disk
```

## Pitfalls

1. **A Python upgrade silently breaks pipx mitmproxy** — the venv keeps
   `lib/python3.12/site-packages` while its interpreter moves on, so `mitmdump`
   dies with `ModuleNotFoundError: No module named 'mitmproxy'` and systemd
   restart-loops. Fix: `pipx reinstall mitmproxy && systemctl --user restart
   agy-bypass-proxy`.
2. **Relative `<FILE:x>` markers resolve against the daemon's cwd.** The wrapper
   records `$PWD` to `~/.hermes/scripts/.agy_client_cwd` and the addon resolves
   relative paths against it. Absolute paths always work.
3. Never `pkill -f "mitmdump --listen-port 8085"` from a shell that itself
   matches the pattern — use `pkill -f "[m]itmdump --listen-port 8085"`.
4. The proxy must be up **before** agy starts its eligibility burst; the wrapper
   waits 10 s and prints the systemd status + fix hint when it stays down.
5. Journal noise is expected: `502` on `CONNECT play.googleapis.com` (client
   already gone) and `/v1internal/` probes.
6. `agy` self-updates. The addon survives 1.1.5 → 1.5.20; if a release changes
   the wire format the symptoms are specific — exit 2 with no output = envelope
   shape, `proto: syntax error (line 2:1)` = missing blank line between events.

## Measured standalone capability

One prompt, no follow-ups: a dependency-free CSV query CLI (count / sum / filter
with six operators / descending sort, RFC-4180 quoted fields), plus its own
unittest suite and README. Result: 12/12 independent acceptance checks, ~3 min,
56 tool calls, 72 model requests across four models (it rotated models on its
own when buckets ran dry). Layout note: it reinterprets ambiguous structure
instructions, so spell out the target tree when it matters. There is no
checkpoint/resume — if quota dies mid-run the files remain, continue with
`agy -c -p "continue"`.
