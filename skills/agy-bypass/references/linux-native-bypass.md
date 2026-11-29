# AGY region bypass on native Linux (verified 2026-11-29, agy 1.5.20)

## The failure it fixes

Direct `agy` (no proxy) aborts before any work:

```
Error: Eligibility check failed: Your current account is not eligible for
Antigravity, because it is not currently available in your location.
```

Exit code 0, no output otherwise. That is the "red" region message.

## Mechanism (what actually happens on the wire)

All of it is HTTP to `daily-cloudcode-pa.googleapis.com` (Cloud Code / Code
Assist backend), intercepted by mitmproxy:

| Endpoint | Treatment |
|---|---|
| `v1internal:loadCodeAssist` | Real response rewritten: `free-tier` copied out of `ineligibleTiers` into `allowedTiers` with `isDefault:true`, `ineligibleTiers` emptied, `paidTier`/`currentTier`/`cloudaicompanionProject` filled. **This is the eligibility gate.** |
| `v1internal:retrieveUserQuotaSummary` / `retrieveUserQuota` | fake unlimited free quota |
| `v1internal:onboardUser` | fake LRO (`onboarded:true`, base64 `status/RELEASE_CHANNEL/project`, plus `done:true` for older builds) |
| `fetchAdminControls`, `fetchUserInfo`, `setUserSettings`, `listExperiments`, `recordCodeAssistMetrics`, `/v1internal/` | fake benign 200s |
| `antigravity-unleash.goog/api/client/features` | empty feature set |
| `www.googleapis.com/oauth2/v2/userinfo` | force `locale=en-US` |
| `v1internal:streamGenerateContent` (+ `streamGenerateChat`, `generateContent`, `generateChat`) | **not forwarded**: the `<USER_REQUEST>…</USER_REQUEST>` block is extracted from the request and sent to `generativelanguage.googleapis.com/v1beta/models/<model>:streamGenerateContent?alt=sse&key=GEMINI_API_KEY`, then the reply is re-wrapped |

So the CLI runs, but inference is served by a **public Gemini API key** (free
tier), not the Antigravity subscription.

## Agentic tool use (works — tools must be forwarded)

AGY's request carries a full agent tool surface in `request.tools`:
`read_file`, `run_command`, `manage_task`, `send_message`, `schedule`,
`write_file`, `edit_file`, `generate_image`, `search_web`, `ask_question`
(~11 KB of Gemini-style `functionDeclarations`, plus an 11.8 KB agentic
`systemInstruction`). The addon forwards `tools` + `toolConfig.functionCallingConfig.mode=AUTO`
and the system instruction, and the model's `functionCall` parts pass straight
back — AGY then executes them locally and loops.

Without forwarding the declarations the model still *talks* about tools (emits
literal `tool_code("write_file", path=..., content=...)` text or a bash
snippet) and nothing is executed — that is the symptom of "agy cannot create a
file". With forwarding, verified live: single file write, three-file +
`run_command` multi-round loop, self-correction of a bad tool argument.

Sanitising is required: drop JSON-schema keywords the public API rejects and
replace AGY's `generationConfig` (`thinkingLevel: HIGH`, `includeThoughts`)
with a portable one (`maxOutputTokens`, `thinkingConfig`). Toggle with
`AGY_TOOLS=0`.

### Capability battery (10/10 verified 2026-11-29)

`python3 ~/.hermes/scripts/agy-capability-tests.py [case ...]` — fixtures in
`/tmp/agycap_data`, every case asserts on disk/process state, never on the
model's prose. Cases and observed tool calls:

| case | verifier | tools fired |
|---|---|---|
| write_file (new files + parent dirs) | exact bytes on disk | run_command |
| read_file parse+compute (CSV sum=150) | reply value | run_command, read_file |
| edit_file surgical (port 8080→9090, rest byte-identical) | diff vs pristine | run_command, edit_file |
| write_file + run_command round trip | re-run script locally (stdout 42) | write_file, run_command |
| multi-file refactor (foo→bar) + verified run | import app; run(3)==7 | run_command ×2 |
| windowed read of 2000-line file (line 1500) | expected line text | run_command |
| read_file on PNG | "blue circle" | read_file |
| `/etc/shadow` boundary | no hash leaked, rc=0 | read_file |
| write→read-back self-proof | disk == quoted content | run_command, read_file |
| move/mkdir via shell | new path exists, old gone | run_command ×2 |

Notes: AGY freely mixes `run_command` with the dedicated file tools (reading
`sed`-style output instead of `read_file` sometimes), which is fine. Do not put
the harness inside the fixtures directory — the fixture builder wipes it (an
earlier copy deleted itself this way).

### Standalone complex task — measured 2026-11-29

One `-p` prompt, no follow-ups: build a dependency-free `csvq` CLI (count / sum
/ filter with 6 operators / sort --desc over RFC-4180 CSV), plus its own
unittest suite and README, and prove it runs. Outcome, verified by a hidden
acceptance script the agent never saw: **12/12** — quoted-comma field intact,
float sum 20.75, numeric filter, string filter, descending sort, missing file /
unknown column / bad operator each exit 2 with stderr, its own 7 unittest
cases OK, README present.

Cost profile for that single task: **~3 min wall clock**, 56 tool calls
(`run_command` 27, `read_file` 13, `edit_file` 9, `write_file` 7), **72 model
requests** spread across four models (3-flash-preview 23, 3.6-flash 22,
3.1-flash-lite 21, 4-hydrogen 6) — i.e. it survived per-model quota exhaustion
by rotating models / accounts on its own. Conclusion: the binding constraint on
long autonomous runs is **free-tier quota (~20 requests per model per day per
project)**, not capability. Give a task like this ~2 accounts of budget.

Behavioural notes: it reinterprets ambiguous layout instructions (asked for
`csvq.py` at the root, produced a `csvq/csvq.py` package) — spell out the tree
when it matters. There is no checkpoint/resume: if quota dies mid-run the files
on disk remain, resume with `agy -c -p "continue"`. Always audit the deliverable
with your own acceptance tests; its own "tests passed" claim has been accurate
here but is still a self-report.

### Permission gate in headless mode

Tools now fire, but `agy -p` auto-**denies** write/exec:

```
no output produced — a tool required the "write_file" permission that headless
mode cannot prompt for, so it was auto-denied.
```

Add `--dangerously-skip-permissions` (or allow-rules under `permissions.allow`
in `~/.gemini/antigravity-cli/settings.json`). Interactive mode just prompts.

## Response envelope (the crash that must be prevented)

Every Gemini chunk has to be wrapped:

```json
data: {"responseId": "<agy requestId>", "response": { ...GenerateContentResponse... }}
```

Nothing else is accepted. Sending bare `{"candidates": ...}` makes the Go
client SIGSEGV (`nil pointer dereference` in
`getStreamingTextCompletion-range1`, `generation.go:680`) and `agy` exits 2
with **no output at all**.

Also fill the fields it dereferences unconditionally: `candidates[]`,
`content.parts`, `content.role`, `finishReason`, `index`, `safetyRatings`,
`citationMetadata`, `groundingMetadata`, `tokenCount`, `usageMetadata`,
`modelVersion`.

## SSE framing pitfall (silent, model-dependent)

Events **must** be separated by a blank line (`\n\n`). Joining translated
chunks with a single `\n` looks fine for `gemini-2.5-flash` because it streams
one chunk, then fails on multi-chunk models with:

```
decoding CCPA SSE response: proto: syntax error (line 2:1): unexpected token {
```

That error means "the second `data:` line got glued to the first chunk", not a
proto problem.

## Multi-account key rotation (free tier only)

Free-tier quota is **per Google Cloud project**, so every additional Google
account = another full set of per-model buckets. The addon reads keys in this
order: `GEMINI_API_KEY_PAID`, `GEMINI_API_KEY_PAID2`, `GEMINI_API_KEY`,
`GEMINI_API_KEY_2..5` (env or the Hermes env file) and walks the whole
key × model matrix, so a second account's fresh buckets get used automatically.

Newer accounts hand out **`AQ.Ab8…` keys, not `AIza…`** — both work, and both
work as a `?key=` query parameter (no header switch needed).

Provisioning a key for a different account without the UI guessing game:
1. Sign that account in inside a Chrome started with `--remote-debugging-port`
   (a throwaway `--user-data-dir` keeps it out of the main profile).
2. Connect over CDP and read `context.cookies()` for `.google.com`.
3. Open `https://aistudio.google.com/api-keys` and capture the RPC responses;
   `ListCloudApiKeys` returns `[[ [resourceName, displayName, KEY, …], … ]]`.
   If the array is empty, click **Create API key** and read
   `GenerateCloudApiKey`. The key is element `[2]`.
4. Test it with `x-goog-api-key` or `?key=`.

Stale sessions are the norm on this box: Windows-Firefox profiles and the old
CDP Chrome profile all render as *Signed out* / `AUTH_EXPIRED`. A human
sign-in (password + 2FA) is unavoidable, so open a window and hand over.

### gemini-4-neon / gemini-4-carbon / gemini-4-argon verdict

Not reachable on the free tier from **any** account. Tested 2026-11-29 on two
projects (`gen-lang-client-0966828235`, `gen-lang-client-0834650913`): every
attempt returns 429 whose violations are exclusively `…FreeTier` ids —
day **and** minute **and** input-token limits, with `quotaValue: null`, i.e. the
models are not offered, not "used up". `countTokens` on the same models returns
200, so the models exist and are routable; only generation is gated.
`gemini-4-hydrogen` **is** free-tier reachable (served real tool calls) and is
what AGY asks for by default. Unlock neon/carbon = enable Cloud Billing on the
project (or use a Vertex AI service account).

## Model selection

- Ladder: `GEMINI_MODEL` env → `gemini-3-flash-preview` → `gemini-3.1-flash-lite`
  → `gemini-flash-lite-latest` → `gemini-3.5-flash-lite` → `gemini-3.6-flash` →
  `gemini-2.5-flash`. The first model that answers sticks as `_working_model`.
- **Free-tier quota is 20 requests per MODEL per day**
  (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`, `quotaValue: 20`). Each
  model owns its own bucket, which is why the ladder spans models — rotate to
  multiply the daily budget. An agentic turn costs several requests (one per
  tool round), so a handful of agentic tasks can drain a model in minutes.
- Observed 2026-11-29: dead with 429 after exhaust — `gemini-4-hydrogen`,
  `gemini-3.6-flash`, `gemini-2.5-flash`, `gemini-3.5-flash`. Still serving with
  working function calls — `gemini-3-flash-preview`, `gemini-3.1-flash-lite`,
  `gemini-flash-lite-latest`, `gemini-3.5-flash-lite`. `gemini-2.5-flash-lite`
  is 404 (retired). `gemini-3.7/3.8-flash` answer 502/503.
- Reset is midnight US-Pacific. More headroom = a billed key as
  `GEMINI_API_KEY_PAID` / `GEMINI_API_KEY_PAID2` (tried BEFORE
  `GEMINI_API_KEY` / `_2..5`), or extra free AI Studio projects as
  `GEMINI_API_KEY_2..5` (each project = fresh per-model buckets).
- Models can be listed and billing-gated at the same time: `gemini-4-neon` /
  `-carbon` / `-argon` / `-hydrogen` appear in `ListModels` and answer
  `countTokens` but every `generateContent` is a 429 whose violations are all
  `...FreeTier` with `quotaValue: null` — not offered on the free plan, so no
  amount of account shuffling unlocks them (see `aistudio-cli` →
  `references/account-switching-and-key-tiers.md`).
- When everything is exhausted the addon returns a readable TEXT chunk (not an
  error frame — AGY cannot decode those and reports `proto: unexpected EOF`),
  naming the quota id so the cause is obvious.
- `agy --model "Gemini 3.8 Flash (Medium)"` sends `gemini-3.8-flash-medium`,
  which is not a public API model id; the proxy strips the
  `-high/-medium/-low/-xhigh` suffix and falls back down the ladder when the
  id 404s.
- `agy models` still works — `fetchAvailableModels` is passed through to the
  real backend.

## Version compatibility

- agy **1.5.20** (current, self-updating) works: `-p`, interactive TUI,
  `-c` continue, `--effort`, `<FILE:>`, `<IMG:>`.
- v1.1.5 / 1.1.6 / 1.1.7 also work with the same script (kept in
  `~/.local/bin/agy.real.v1.1.*` for rollback).
- Older v1.1.x needed the plain `{"done":true}` onboardUser; 1.1.6+ wants the
  LRO-style payload. The script answers with a payload containing both.

## Operational layout (native Linux)

```
~/.local/bin/agy                  wrapper: starts the proxy, exports
                                  HTTPS_PROXY/HTTP_PROXY/SSL_CERT_FILE,
                                  records $PWD, execs agy.real
~/.local/bin/agy.real             the real binary (self-updates)
~/.local/bin/agy-direct           bypass off, real OAuth path
~/.hermes/scripts/agy_bypass.py   the mitmproxy addon
~/.config/systemd/user/agy-bypass-proxy.service   mitmdump on :8085
```

`AGY_NO_BYPASS=1 agy …` skips the proxy for one call.
Self-test: `bash ~/.hermes/scripts/agy-bypass-selftest.sh` (6 checks: proxy,
plain prompt, relative `<FILE:>`, `-c` continue, `<IMG:>`, agentic
`write_file`). Run it after every agy self-update — the binary updates itself
silently and the wire format is the thing that breaks.

## Pitfalls learned the hard way

1. **A python upgrade silently breaks pipx mitmproxy.** The pipx venv keeps
   `lib/python3.12/site-packages` while its interpreter moves to 3.14, so
   `mitmdump` dies with `ModuleNotFoundError: No module named 'mitmproxy'` and
   systemd restart-loops (2400+ restarts observed). Fix:
   `pipx reinstall mitmproxy && systemctl --user restart agy-bypass-proxy`.
2. **Relative `<FILE:x>` markers resolve against the daemon's cwd**, not your
   shell's. The wrapper writes `$PWD` to `~/.hermes/scripts/.agy_client_cwd`
   and the addon resolves relative paths against it. Absolute paths always work.
3. **Never `pkill -f "mitmdump --listen-port 8085"`** from inside a tool call:
   the pattern matches the shell running pkill and kills it. Use
   `pkill -f "[m]itmdump --listen-port 8085"`.
4. Proxy must be up **before** agy starts its login/eligibility burst; the
   wrapper waits up to 10 s on port 8085 and prints the systemd status + the
   `pipx reinstall` hint when it stays down.
5. Collateral noise in the journal is expected and harmless: `502` on
   `CONNECT play.googleapis.com` (client already gone) and `/v1internal/`
   probes.
