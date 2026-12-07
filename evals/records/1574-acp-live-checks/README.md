# #1574: ACP cancellation, signed-out mapping, full model ids and usage-limit shapes with the real adapters

Follow-up of #1554, which made ACP the default transport for Codex and Claude Code. #1489 could not observe
four behaviours: cancellation, signed-out mapping, usage-limit mapping and full Claude model ids. Each check below
uses the real pinned adapters (`@agentclientprotocol/codex-acp` 2.13.0 and `@agentclientprotocol/claude-agent-acp`
0.114.0, Still's lockfile and pinned Node.js) in an eval sandbox on the synthetic seed `synthetic-terra`.

All runs use subscriptions only. The Claude Code token comes from the seed (#1444, owner-approved for this use) and
Codex uses the eval user's own login. No API key, no live store and no owner data were used. Product `src/` was
`origin/main` `6047660c` for every sandbox run.

## Tools (this folder)

- `drive.py`: one sandbox Work over ACP. It drives the sandbox's own HTTP API (local login, worker selection,
  Judgment AI) and the eval's Bot API stand-in (`fake_telegram`); the owner's message goes through the paired chat.
  The owner's Stop is Telegram's `stopped_message_generation` on the Work's draft, which is the product's only owner
  Stop for a running Work (`telegram_surface.ingest_stop`). The script prints one JSON record. That record holds the
  Work status, the `subscription_engine` rows (whitelisted keys), turn provenance and the owner-visible messages.
  Process counts cover only processes whose command line contains the sandbox folder (`pgrep -f`, never a listing).
  Each run used the machine test lock.
- `probe.py`: `initialize`, `session/new` and `session/set_config_option` against an adapter. It sends no prompt
  and makes no model call. It prints the session's options and the adapter's answer or JSON-RPC error for each
  set. The account email an adapter reports is not printed.

## 1. Cancellation (owner Stop mid-turn)

Message: the research scenario `presence-chat-research-takes-a-while` (three Haeundae stays compared). The driver
waited until the adapter process was running and then 45 s more, then pressed Stop on the draft.

| | Codex (gpt-6.2-sol, high) | Claude Code (opus, high) |
| --- | --- | --- |
| adapter process seen | 25.0 s after the message | 23.3 s |
| Stop sent | 70.3 s | 69.3 s |
| processes under the sandbox `tools` folder before Stop | 3 | 2 |
| adapter and agent processes gone after Stop | 2.3 s | 2.5 s |
| Work settled after Stop | 2.9 s | 3.1 s |
| engine row | `failed`, `failure_class: stopped` | `failed`, `failure_class: stopped` |
| Work status | `failed` | `failed` |
| processes under `tools` 60 s later | 0 | 0 |
| processes under the sandbox after the server stopped | 0 | 0 |
| Works in the store | 1 (no new or related Work) | 1 |

- The turn ends promptly. The owner gets "멈춤 요청을 받았어요…" and then the not-completed message. That message
  says the same request was not handed over again ("같은 요청을 다시 맡기지 않았습니다"). One `subscription_engine`
  run is recorded, with no retry, CLI fallback or second Work. No bridge call is recorded after the Stop. The
  Claude Code Work's three `web_search` rows at the stop instant are the engine's own searches, recorded from its
  reports when the turn ended, not new effects.
- The product has no `stopped` Work status (`work_status.py`). A Work the owner stopped mid-turn is recorded as
  `failed`, and its engine row carries `failure_class: stopped` (`interruption_error`), as on the CLI path. The
  issue's "the Work records `stopped`" therefore holds as the failure class, not as the Work status.

## 2. Signed out

| Case | Where it stops | Failure class | Owner message |
| --- | --- | --- | --- |
| Claude Code, token removed from the seed copy before start | `POST /api/subscription-engines/connect` refuses the worker | (no Work) | "Claude Code에 로그인되어 있지 않아 전환하지 않았어요. 터미널에서 `claude setup-token`을 실행하고 …" |
| Codex, empty `CODEX_HOME` before start | connect refuses | (no Work) | "Codex에 로그인되어 있지 않아 전환하지 않았어요. 터미널에서 `codex login`을 실행해 로그인하세요." |
| Claude Code, connected signed in, token removed before the message | the ACP turn: the adapter reports `_auth/status_update` `kind: none`, then the turn errors | `auth` (reason `agent_error`) | "엔진 로그인이 필요합니다. 설정 › AI 연결에서 로그인을 확인하세요." |
| Codex, connected, `auth.json` removed before the message | Still's own login-file check before launch (`owner_codex_environment`) | `auth` (reason `codex-login-file-missing`) | same sign-in signal |
| Codex adapter directly, empty `CODEX_HOME` (`probe.py`) | `session/new` | JSON-RPC `-32000` "Authentication required"; Still maps this code to `auth` | (probe only) |

- Each signed-out Work ran one `subscription_engine` attempt. No turn was relaunched on the CLI path (no
  `transport_fallback` in provenance). The Claude Code turn did not fall back because a sign-in failure is not an
  adapter cause (`acp_fallback_reason`). The Codex refusal came before launch and is not an adapter cause either.
- A Claude Code adapter with no token in an empty HOME reports "Not logged in" (`kind: none`) at `initialize`.
  The owner's macOS keychain login was not picked up.
- Not a signed-out state, recorded for completeness: a Codex login file that exists but is not a login (`{}`)
  passed the connect check. The adapter then refused `session/new` with `-32603` and `data.details` "plan type is
  required for chatgpt authentication". Still recorded `engine-failed` with "엔진 응답: Internal error". The
  adapter's `details` text is not read (`acp_client._agent_error` reads `data.message`). A real signed-out Codex has
  no file or a 401 (both `auth` above), so this was left as is.

## 3. Full model ids

`probe.py`, signed in, no prompt:

| Adapter | Model option values offered | Set | Answer |
| --- | --- | --- | --- |
| claude-agent-acp | `default, sonnet, fable, opus, haiku` | `claude-opus-5-5` | accepted, current `opus` |
| | | `opus` | accepted, current `opus` |
| | | `claude-sonnet-5-5` | accepted, current `sonnet` |
| | | `not-a-model` | `-32602` "Invalid value for config option model: not-a-model. Model 'not-a-model' not found" |
| | effort `default, low, medium, high, xhigh, max` | `effort=medium` | accepted |
| codex-acp | `gpt-6.2-sol, gpt-6.2-astra, gpt-6.1-terra, gpt-6.1-sol, gpt-6-astra, gpt-6-sol, gpt-6-luna, gpt-5.6-luna` | `gpt-6.2-sol` | accepted |
| | | `gpt-6.2-sol/medium`, `not-a-model` | `-32602` "Invalid params" (exact match only) |
| | reasoning_effort `low … ultra` | `medium` | accepted |

claude-agent-acp resolves a full id or an alias to its own option (`resolveModelPreference`, `session-model.js`).
codex-acp matches exactly, and Still's Codex catalog ids are the adapter's ids.

Sandbox Works with the worker model pinned through Still's own Main AI setting, asking for today's Seoul weather
with a source (a lookup, so the worker runs):

| Pin | Status | `requested_model` | Model that answered (`reported_model`) |
| --- | --- | --- | --- |
| Claude Code `claude-opus-5-5` | succeeded | `claude-opus-5-5` | `claude-opus-5-5` |
| Claude Code `opus` | succeeded | `opus` | `claude-opus-5-5` |
| Codex `gpt-6.2-sol` | succeeded | `gpt-6.2-sol` | `gpt-6.2-sol` |

No set was refused, so no mapping change is needed. (A first attempt asked which model was answering. The plan
answered that from the setting without running the worker, C16 #749, so it was replaced by the lookup.)

## 4. Usage limit (source read; not induced)

Source: the pinned adapters' `dist`, and the Claude Agent SDK 0.3.333 that claude-agent-acp bundles. Still sends no
client capabilities at `initialize`, so both adapters use their plain ACP v1 error path.

| Adapter shape | Still's mapping before this PR |
| --- | --- |
| Codex `usageLimitExceeded`: `-32603`, `data: {message, codexErrorInfo: 'usageLimitExceeded'}` | `usage-limit` (fixture test already present) |
| Codex `unauthorized` / HTTP 401: `-32000` | `auth` |
| Claude `errorKind: rate_limit` (`-32603 "Internal error: <text>"`, `data: {errorKind, rateLimit}`) | `usage-limit` (429) |
| Claude `billing_error`, `account_on_hold` | `usage-limit` (402) |
| Claude `authentication_failed`, `oauth_org_not_allowed`, "run /login": `-32000` | `auth` |
| **Claude usage-limit message with no error kind**: `-32603 "Internal error: You've hit your weekly limit · resets …"`, no data. The adapter itself recognises these by the SDK's `USAGE_LIMIT_ERROR_PREFIXES`. | **`engine-failed`** when the text is not one of `_USAGE_LIMIT`'s forms ("You've hit your weekly limit", "You're out of usage credits", "Your org is out of usage · …"). The Claude Code CLI path reads the same text the same way. |
| **Codex failed turn other than usage limit / 401** (e.g. `rateLimitExceeded`, `serverOverloaded`): an agent text chunk with the service's message, then `stopReason: end_turn`, no error | Read as a completed turn: the error text becomes the answer. Not a usage limit. Filed as **#1577** (it needs the adapter's typed failure channel or ACP v2, a larger change). |

Fix in this PR: Claude Code's usage-limit text is also read against the SDK's own published list.
`bounded_execution.CLAUDE_USAGE_LIMIT_PREFIXES` copies `USAGE_LIMIT_ERROR_PREFIXES`, pinned to the bundled SDK
version, and a prefix counts at the start of the text, a line or after the JSON-RPC `: ` label. `classify_failure`
uses it for `claude-code` on both transports. Tests that fail before the change:
`test_a_usage_limit_the_adapter_reports_without_an_error_kind_is_a_usage_limit` (ACP fixture, the adapter's exact
error form) and `test_claude_codes_published_usage_limit_messages_are_usage_limits`. The second also checks that a
prefix inside other text and an unrelated error stay `engine-failed`.

Other Claude `errorKind` values Still does not map (`overloaded`, `server_error`, `invalid_request`,
`model_not_found`, `verification_required`, `cloud_credential_error`, …) still end as `engine-failed`, not as a
usage limit or sign-in failure. They are noted on #1577.

## Evidence class

Checks 1 to 3 are sandbox runs with the real pinned adapters and subscription logins on a synthetic seed, plus
`probe.py`, which sends no prompt. Check 4 is a source read of the pinned adapters and the bundled SDK, plus
fixture tests. Nothing here was observed live, and nothing was induced against a real usage limit.
