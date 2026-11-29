---
name: agy-bypass
description: Drive AGY (Antigravity/Code Assist) via your paid agy OAuth login — Hermes-native agyx tool for text, local file read/write, image analysis, image generation, and a self-healing coding loop.
version: 2.4.0
author: Peter
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [agy, antigravity, bypass, gemini, mitmproxy, agyx, image, files]
    category: devops
---

# AGY Bypass (expanded)

`agyx` is a **Hermes-native tool** (`tools/agyx_tool.py`, registered as `agyx`
in the `agy` toolset). It is backed by the user's **paid `agy` OAuth login** —
ALL capabilities (text, file read, image analysis, file write, image
generation, and a self-healing coding loop via `exec`/`verify`/`auto_fix`) are
driven through the `agy` CLI using the paid subscription. No Gemini API key is
required for the primary path.

A **key-only fallback** exists: when `agy` is not installed but a
`GEMINI_API_KEY` is set, the tool falls back to the public Gemini REST API for
text/read/write/analysis and (if the key has image quota) image generation.

The `agy` + mitmproxy proxy path runs the real CLI (chat, `<FILE:>`/`<IMG:>`
context, multi-turn, and agentic tool calls) against a public Gemini API key —
see the Quick Start below. `agyx` is the alternative paid-OAuth path.

## Standalone plugin (drop-in, public)

`agyx` is also shipped as a **self-contained Hermes plugin** (no core edits),
so other agents/users can install it without touching `tools/`. Public repo:

- **https://github.com/lesterppo/hermes-agyx** — privacy-scrubbed, MIT,
  network-free tests, GitHub Actions CI.

Install (pick one):
```bash
# A: copy the plugin dir into your Hermes plugins search path
mkdir -p ~/.hermes/plugins
cp -r agyx_plugin ~/.hermes/plugins/agyx_plugin
# B: pip-install the package (same result)
pip install .
```
Restart Hermes; `agyx` appears in the `agy` toolset, gated by `agy`/key
availability. The plugin registers via `ctx.register_tool(...)` in its
`register()` — it never edits core Hermes files. See
`references/plugin-and-publish.md` for how the in-repo tool is extracted into
this standalone form and published privacy-safely.

## Capabilities matrix

| Capability        | `agy` (mitmproxy)        | `agyx` (paid agy OAuth)     |
|-------------------|--------------------------|-----------------------------|
| Chat / Q&A        | Yes                      | Yes                         |
| Local file READ   | Yes (`<FILE:path>`)      | Yes (`read=`)               |
| Image ANALYSIS    | Yes (`<IMG:path>`)       | Yes (`img=`)                |
| Local file WRITE  | Yes — agentic `write_file`/`edit_file`/`run_command` fire once the addon forwards AGY's tool declarations; headless needs `--dangerously-skip-permissions` | Yes (agy write_to_file) |
| Image GENERATION  | Yes (paid sub, internal Cloud Code API) | Yes (agy generate_image, paid OAuth) |

## Quick Start — `agy` (mitmproxy, chat + read-only markers)

On this Linux box everything is wired: `agy` is a wrapper that starts the
mitmdump addon (`~/.config/systemd/user/agy-bypass-proxy.service`, port 8085),
exports `HTTPS_PROXY` + `SSL_CERT_FILE`, and execs `agy.real` (currently
1.5.20, self-updating). Just run it:

```bash
agy -p "Summarize the repo in 3 bullets"
agy -p "Review <FILE:~/proj/main.py> for bugs"      # relative paths OK
agy -p "What is wrong with <IMG:~/shot.png>?"
agy -c -p "follow-up"                                # multi-turn
agy --dangerously-skip-permissions -p "create x.txt with HELLO"   # agentic
AGY_NO_BYPASS=1 agy -p "..."                         # skip the proxy once
bash ~/.hermes/scripts/agy-bypass-selftest.sh        # proof battery
```

Agentic tools (write_file / run_command / edit_file / search_web …) DO work:
the addon forwards AGY's function declarations so the model emits real
`functionCall`s. Headless runs need `--dangerously-skip-permissions`, otherwise
the tool call is auto-denied (see `references/linux-native-bypass.md`).

Mechanism (loadCodeAssist tier rewrite + streamGenerateContent rerouted to a
public Gemini API key), the `{"responseId","response"}` envelope the Go client
requires, the `\n\n` SSE framing trap, and the pipx-mitmproxy python-upgrade
trap are documented in `references/linux-native-bypass.md`.

Equivalent manual invocation:
# 1. Start the proxy (background)
mitmdump -s ~/.hermes/scripts/agy_bypass.py --listen-port 8085 &

# 2. Run agy through it (SSL_CERT_FILE points the Go binary at the MITM CA;
#    no sudo / system install needed)
export HTTPS_PROXY=http://127.0.0.1:8085
export HTTP_PROXY=http://127.0.0.1:8085
export SSL_CERT_FILE=~/.mitmproxy/mitmproxy-ca-cert.pem
export NO_PROXY=localhost,127.0.0.1

agy -p "Summarize the repo in 3 bullets"
# read a local file into context:
agy -p "Review <FILE:~/proj/main.py> for bugs"
# analyze a local image:
agy -p "What is wrong with <IMG:~/shot.png>?"
```

## Quick Start — `agyx` as a Hermes-native tool

`agyx` is registered in the `agy` toolset. The agent calls it like any other
tool; args:

- `prompt` (str): the task. For generation, use `gen` instead (prompt may be empty).
- `read` (list[str]): local file path(s) to read into context (text inlined;
  non-text/binary handed to agy's view_file).
- `img` (list[str]): local image path(s) for agy to analyze via view_file.
- `gen` (str): generate an image from this prompt and save it to `out_dir`.
  Uses your **paid `agy` OAuth login** (internal Cloud Code generate_image).
- `exec` (str): a shell command for `agy` to run via its `run_command` tool
  (e.g. `python3 solution.py`). Its output is included in the reply — use for
  build/run/verify steps. This makes `agyx` a real coding-agent loop.
- `verify` (str): a shell command the **tool itself** runs after `agy` finishes
  to check success (non-zero exit = failure). Bounded to `min(timeout,120)s`.
  Only runs if you pass it. Pairs with `auto_fix`.
- `auto_fix` (bool): if `true` and `verify` fails (non-zero), re-prompt `agy`
  with the failure output and re-verify, repeating until `verify` passes or
  `max_fix_rounds` is reached. Bounded — **never** an unbounded loop.
  `result["auto_fixed"]` reports whether the last retry made `verify` pass;
  `result["fix_rounds"]` counts retries taken; `result["rounds"]` counts total
  `agy` calls (initial + retries).
- `max_fix_rounds` (int, default 1, **hard cap 3**): max auto-fix retries when
  `auto_fix=True`. The self-healing loop never exceeds this.
- `watch_dirs` (list[str]): extra directories to watch for created/modified
  files, beyond `out_dir`. Parents of every `read` path are auto-watched. Use
  this when `agy` edits an existing repo OUTSIDE `out_dir` — otherwise those
  edits are invisible in `written_files`.
- `timeout` (int, default 300): per-`agy`-call timeout. Each invocation (incl.
  every auto-fix retry) is bounded by this.
- `out_dir` (str): where written/generated files land (default `./agyx_out`).
- `model` / `img_model` (str): ONLY used by the key-only fallback when `agy`
  is absent; ignored on the primary paid-agy path.

**Auth:** primary path = `agy` CLI paid OAuth (no API key needed). Fallback =
`GEMINI_API_KEY` direct REST when `agy` is not installed. Both are service-gated
(zero schema footprint until one is available).

`think` (bool): enable Gemini thinking. `max_iter` (int): loop cap.

**Structured errors:** `agy` exits 0 even when its agent loop aborts (quota,
auth, "Agent execution terminated due to error"). The tool now detects those
sentinels and returns `success:False` with `error` detailing the failure,
instead of masquerading a failed run as success. If `verify` still fails after
all fix rounds, `success:False` is returned with `verify_exit` + last output.

Every result also carries `elapsed_s` (real wall-clock seconds for the task) so
you can watch quota/latency cost. Concurrent `agyx` calls are serialized by a
cross-process lock (agy shares one OAuth/browser profile), so two simultaneous
calls can't corrupt each other's session.

Returns compact JSON: `{"success", "text", "written_files" (incl. out-of-tree
edits via watch_dirs/read parents), "images", "verify_exit", "verify_output",
"rounds", "auto_fixed"/"fix_rounds" (if auto_fix ran), "elapsed_s", "error"}`.

**Self-healing coding loop example** (all via paid `agy`): read buggy code →
`agy` fixes + writes a test → `exec` runs it → `verify` checks exit code → on
failure `auto_fix` asks `agy` to fix once. The shell is only ever executed by
`agy`'s `run_command` (for `exec`) or by the tool's own bounded `verify` — never
by an unbounded internal loop.

## Quick Start — `agyx` CLI (terminal, same module)

```bash
# Text + read a file + analyze an image:
~/.hermes/scripts/agyx.py "Explain what this script does" \
  --read ./script.py --img ./diagram.png --out-dir ./agyx_out

# Generate an image (saved to --out-dir):
~/.hermes/scripts/agyx.py "unused" --gen "A blue circle on white" --out-dir ./agyx_out
```

`agyx` auto-clears proxy env vars (so a running mitmproxy doesn't intercept
it) and honors the Gemini free-tier 429 retry window internally.

## Model Config

Edit `~/.hermes/scripts/agy_bypass.py` (or set env before the service starts):
```python
MODEL_LADDER = [<GEMINI_MODEL env>, "gemini-3-flash-preview", "gemini-3.1-flash-lite",
                "gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.6-flash",
                "gemini-2.5-flash"]   # first that answers sticks
GEMINI_THINKING = False             # GEMINI_THINKING=1 to enable
```
The ladder must span several model ids: the free tier meters **20 requests per
model per day per project**, and one agentic turn costs one request per tool
round. A billed key placed in `GEMINI_API_KEY_PAID` is tried before everything
else. `agy --model "Gemini 3.8 Flash (Medium)"` sends a non-public id
(`gemini-3.8-flash-medium`); the proxy strips the effort suffix and falls back
down the ladder when it 404s. Full per-model availability table and the
free-vs-paid test recipe: `references/linux-native-bypass.md` plus the
`aistudio-cli` reference `account-switching-and-key-tiers.md`.

## Image Generation (IMPORTANT — paid subscription only, internal API)

`agyx`'s direct public-endpoint path (`generativelanguage.googleapis.com`) CANNOT
generate images with any auth you have:

- **Free-tier API key** (`GEMINI_API_KEY`): image models (`gemini-2.5-flash-image`,
  `gemini-3.1-flash-image-*`, `gemini-3-pro-image-*`) return **HTTP 429** — image
  generation is gated behind a paid plan on the public API.
- **`agy`'s OAuth token** (`~/.gemini/oauth_creds.json`): carries scope
  `cloud-platform` + `userinfo` only. The public Gemini endpoint requires the
  **`generative-language`** OAuth scope → returns **401/403** (`ACCESS_TOKEN_SCOPE_INSUFFICIENT`).
  Refreshing that token fails (wrong OAuth client_id), so it cannot be upgraded.

**But image generation DOES work with your paid subscription** — through `agy`'s
own internal Cloud Code API (`google.internal.cloud.code.v1internal.CloudCode`,
model `gemini-3-flash-agent`), which has a built-in `generate_image` agent tool
gated by the paid plan. Proven live: `agy -p "Generate an image ... save to
/tmp/agy_gen_proof.png"` wrote a valid 100×100 PNG.

### Option A — `agyx` image-gen is routed through `agy` (IMPLEMENTED)

`agyx(gen="...")` shells out to `agy` (reusing your existing paid OAuth login,
no new keys) and returns the saved image path. **All** `agyx` capabilities
(text / file-read / image-analysis / file-write / exec / gen) now route through
`agy`'s paid OAuth login — the direct public endpoint is only a key-only fallback
when `agy` is absent. This is the robust path — `agy`'s live session token is
managed by the binary; do not try to replay `oauth_creds.json` (it won't refresh).

### Option B (not recommended) — call the internal endpoint directly

The internal Cloud Code image endpoint is not a stable public REST contract, and
`agy`'s live token lives in-memory (not in `oauth_creds.json`). Fragile; avoid.

Verification recipe (no secrets printed) is in `references/image-gen-auth.md`.

## Architecture

```
agy  → mitmdump (agy_bypass.py) → setup faked → daily-cloudcode-pa.googleapis.com
                              → streamGenerateContent → Gemini API → AGY envelope
                                                  (markers inlined into prompt)

agyx → `agy` CLI (paid OAuth, Google internal Cloud Code API) — PRIMARY PATH:
        - read=      → text inlined / agy view_file
        - img=       → agy view_file on the image
        - write      → agy write_to_file into out_dir
        - gen=       → agy generate_image (paid subscription)
        (out_dir is diffed before/after to report written_files + images)
      ↳ FALLBACK (only if agy absent AND GEMINI_API_KEY set):
        - direct generativelanguage.googleapis.com?key=… for text/read/write/analysis
          and (if key has image quota) image generation
```

## Pitfalls

- **Free-tier quota is tight** — `gemini-3.5-flash` is ~20 req/min; image
  models (`gemini-2.5-flash-image` etc.) return **429** on the free API key
  (image generation is gated behind a paid plan). `agyx` waits out 429 windows
  automatically; for image-gen you need a key with image quota.
- **`agy` via the bypass is a full agent, not chat-only** — but only when the
  addon forwards `request.tools` + `toolConfig.functionCallingConfig.mode=AUTO`
  + `systemInstruction`. Without that forwarding the model emits literal
  `tool_code("write_file", ...)` text or a bash snippet and NOTHING runs; that is
  the "agy cannot create a file" symptom. With it, tools execute locally in a
  multi-round loop. Headless runs also need `--dangerously-skip-permissions`
  (or `permissions.allow` rules) — otherwise the call is auto-denied with
  "headless mode cannot prompt".
- Requires mitmproxy CA cert: `SSL_CERT_FILE=~/.mitmproxy/mitmproxy-ca-cert.pem`
  (no sudo). The CA lives at `~/.mitmproxy/mitmproxy-ca-cert.pem`.
- Port 8085 default (change in both the `mitmdump` launch and the `HTTPS_PROXY`).
- System prompt is FORWARDED as `systemInstruction` now — AGY's agentic persona is
  what makes tool calls fire. Do not strip it (an older build of the addon did,
  and chat then read like a plain completion).
- `agyx` is a Hermes-native tool (registered in `tools/agyx_tool.py`, in core
  tools gated on `agy` availability, then `GEMINI_API_KEY`) — NOT just a CLI
  wrapper. The `~/.hermes/scripts/agyx.py` CLI is a thin shim over the same module.
- **All agyx capabilities use your paid `agy` OAuth login** (text, file read,
  image analysis, file write, image generation). No Gemini API key is needed
  for the primary path. A `GEMINI_API_KEY` only enables the key-only fallback
  when `agy` is not installed.
- `agy` is authenticated via Google OAuth (ADC / `~/.gemini/oauth_creds.json`).
  Test paid features by driving `agy` itself (e.g. `agy -p "generate image, save
  to /tmp/x.png"`), not by replaying its token against the public API.
- **VERIFY BEFORE CLAIMING — with a REAL, COMPLICATED task, not just a mock.**
  Unit tests (mocking `agy`/subprocess/Gemini) only prove parse/save/loop logic;
  they never prove a capability works. Drive the real paid path through
  `registry.dispatch("agyx", {...})` for at least one hard task, e.g. a
  multi-file bug fix against a PRE-WRITTEN strict pytest suite the agent cannot
  edit (grades its own work is a loophole) plus `exec`+`verify`+`auto_fix`. When
  you design the test to deliberately under-specify so `verify` fails on round 1,
  you also exercise the live `auto_fix` retry (it is otherwise only
  unit-tested). This session found two real gaps only by running the live hard
  task: (1) in-place edits outside `out_dir` were invisible in `written_files`
  because the dir-diff used a path *set*, not mtime/size — fixed by tracking
  `{path:(mtime_ns,size)}` and adding `watch_dirs` (parents of every `read`
  path are auto-watched); (2) `agy` exits 0 even when its agent loop aborts
  ("Agent execution terminated due to error") so the tool must detect sentinels
  and return `success:False`. The live-only nature of gaps means: **ship only
  after a genuine live complicated task passes**, then add the bounded
  `max_fix_rounds` (cap 3), `elapsed_s`, and a cross-process agy lock (agy
  shares one OAuth/browser profile) — see `references/agyx-coding-loop-and-gaps.md`.
- Turning a script into a Hermes-native tool: see
  `references/agyx-native-tool.md` (registry.register pattern, toolset wiring,
  thin-CLI-shim, and the required `registry.dispatch` verification step).
- **Publishing = extract to a standalone plugin, then scrub, then push.** Keep
  the in-repo `tools/agyx_tool.py` (core) as the dev source, but the public
  artifact must be a plugin that registers via `ctx.register_tool` and does NOT
  modify core Hermes files. Strip the bottom `registry.register(...)` block and
  the `from tools.registry import ...` from the copied module; provide a local
  `tool_error` shim so the module imports without a full core import. Scrub
  every `/home/*`, email, token, and `.pem`/secret path before `git push`; the
  README/SKILL must let a *new* agent install and verify unaided. See
  `references/plugin-and-publish.md`.

## References (session-specific detail)

- `references/linux-native-bypass.md` — **start here for the CLI bypass**: the
  exact Cloud Code endpoints faked, the `{"responseId","response"}` envelope,
  the `\n\n` SSE separator crash, model ladder, agy 1.5.20 compatibility,
  pipx-mitmproxy python-upgrade breakage, `<FILE:>` cwd resolution, self-test.
- `references/marker-enrichment.md` — how `<FILE:>`/`<IMG:>` prompts are
  inlined into the `agy`+mitmproxy request (read-only local context through the
  chat path), and its limitations vs the `agyx` native tool.
- `references/sse-format-debugging.md` — AGY SSE envelope translation details.
- `references/image-gen-auth.md` — image-generation auth diagnosis (free key
  429, OAuth scope 403, the working `agy` internal-API path) + verification recipe.
- `references/agyx-native-tool.md` — how to turn a standalone script into a
  Hermes-native tool (`registry.register` + toolset + thin CLI shim + the
  required `registry.dispatch` verification step), the `discover_builtin_tools()`
  "Unknown tool" trap, and the current all-via-paid-agy routing.
- `references/agyx-testing-recipe.md` — deterministic live-verification harness
  (registration check, 5-path dispatch sweep, self-healing coding-loop example)
  to re-prove `agyx` works through the paid `agy` login after any refactor.
- `references/agyx-coding-loop-and-gaps.md` — the exec/verify/auto_fix
  self-healing loop, how to deliberately trigger the auto_fix retry live
  (verify-demands-more trick), the in-place-edit detection fix (_snapshot_dir
  → mtime/size + _changed_files noise filter), test-mock signature pitfalls,
  and resolved gaps (structured error surface, out-of-tree diff scope,
  max_fix_rounds, shared-profile lock).
- `references/plugin-and-publish.md` — extract the in-repo `tools/agyx_tool.py`
  into a standalone privacy-safe Hermes plugin, scrub PII, and publish to a
  public GitHub repo another agent can install and verify unaided.
