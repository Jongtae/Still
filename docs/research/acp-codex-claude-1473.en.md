# Running Codex and Claude Code through the Agent Client Protocol (#1473)

## Question

Still drives Grok through the Agent Client Protocol (`acp_client.py`, #1404) but parses Codex `exec --json` and Claude Code `stream-json` output with its own code for each CLI. Three delivery-evidence defects found in #1439, and the stall watch added in #1442, all sit in that per-CLI parsing. Can Codex and Claude Code move to ACP, so one standard replaces the parsing?

The owner authorized this spike on 2026-12-04, including use of the owner's own subscription logins for a few short turns.

## Candidates

| Package | Version tested | Licence | Maintainers | Notes |
| --- | --- | --- | --- | --- |
| `@agentclientprotocol/codex-acp` | 2.13.0 (published 2026-12-03) | Apache-2.0 | the Agent Client Protocol organization (also Zed maintainers) | Successor of the deprecated `zed-industries/codex-acp` |
| `@agentclientprotocol/claude-agent-acp` | 0.114.0 (published 2026-12-03) | Apache-2.0 | same | Built on the Claude Agent SDK; successor of `@zed-industries/claude-code-acp` |
| Community adapters (`claude-code-acp`, `adapter-acp`, `acp-adapter`, `claude-code-cli-acp`) | not tested | various | individuals | Rejected: the official organization's adapters exist and are maintained |
| Vercel `@ai-sdk/harness-codex`, `@ai-sdk/harness-claude-code` ([changelog](https://vercel.com/changelog/use-acp-compatible-harnesses-with-the-ai-sdk-harness-layer)) | not tested | — | Vercel | Vercel recommends them over ACP for these two agents. They are TypeScript SDK harnesses, not a protocol Still's Python side can speak; rejected for Still |

Installed size: both adapters together came to 858 MB in `node_modules`. They bundle the agent runtimes (the Codex binary and the Claude Agent SDK).

## Test (local operating observation, 2026-12-04)

Setup:
- Both adapters were installed into a temporary folder with `npm --prefix`. Nothing was installed globally, and the folder was removed afterwards.
- Each turn ran with an empty temporary `HOME`.
- Claude Code got the owner's Still-stored token as `CLAUDE_CODE_OAUTH_TOKEN`. Codex got only a copy of `auth.json` in a temporary `CODEX_HOME`.
- No API key was set, and no token value was printed.
- Turns ran through Still's own `acp_client.run_turn`, plus a small script using the same `acp` SDK.

| Requirement (from #1473) | Codex (`codex-acp`) | Claude Code (`claude-agent-acp`) |
| --- | --- | --- |
| Subscription login, no API key | Works with `auth.json` in an isolated `CODEX_HOME`. Auth methods offered: `chat-gpt`, `api-key` | Works with `CLAUDE_CODE_OAUTH_TOKEN` and an isolated `HOME`. No auth method needs to be selected |
| Isolated config (today `--ignore-user-config`, isolated HOME) | Isolated `CODEX_HOME` | Isolated `HOME` |
| Model selection | `set_config_option model`; the catalog lists `gpt-6.2-sol` … `gpt-5.6-luna`. Applied | `set_config_option model` (`default`, `sonnet`, `fable`, `opus`, `haiku`). Applied |
| Effort | `reasoning_effort` (`low` … `ultra`). Applied | `effort` (`default`, `low` … `max`). Applied |
| Observed model (turn provenance) | Reported in the prompt result's `quota.model_usage` | Reported in each `usage_update` (`_claude/model`, e.g. `claude-haiku-5-5`) and in `quota.model_usage` |
| Token usage | In the prompt result (`quota.token_count`) | Same, plus a per-update USD cost estimate |
| Native web search | Works; reported as a `search` tool call | Works; reported as a `fetch` tool call |
| Tool-event stream (stall watch #1430, delivery evidence #1439) | `tool_call` / `tool_call_update` with `kind` and `status` | Same, more granular |
| Per-call permission for consequential actions | **Only with an explicit mode.** In mode `read-only`, the shell command was sent as an `execute` permission request; `reject_once` was honored and nothing ran. **Without setting a mode**, a file write in the working folder ran with no request | **Only with an explicit mode.** In mode `default`, both the shell command (`execute`) and the file write (`edit`) were sent as permission requests; `reject_once` was honored and nothing ran. **Without setting the mode**, a file write ran with no request |
| Still's MCP bridge tools | `mcp_capabilities`: stdio, http and acp. Not exercised here; Grok already uses the same `acp_client` MCP path | Same, plus sse. Not exercised here |
| Cancellation | Not exercised; `acp_client` ends the process group as it does for Grok | Not exercised |
| Usage-limit and sign-in signals | Not observed: no limit was hit, and the logged-in path was the only one tried. Adapters report an `auth/status_update` notification that `acp_client` does not handle yet (logged as "method not found", harmless) | Same |
| Session resume, fork, list | Offered (`load_session`, `resume`, `fork`) | Offered |

Turn times for one web-search question were 21.5 s (Codex) and 19.5 s (Claude Code). These are single observations and not a latency measurement.

## Findings

1. **Feasible.** Both official adapters ran on the owner's subscriptions in isolated homes. They took model and effort, reported the observed model and usage, and streamed typed tool events. Today Still derives each of these from per-CLI stream parsing.
2. **The permission boundary needs an explicit mode on every session.** With the adapter's initial mode, a file write in the working folder ran without asking. With `read-only` (Codex) or `default` (Claude Code) set explicitly, every shell command and write was sent to Still as a per-call permission request, and Still's existing `acp_client` answers those with `allow_once`/`reject_once` only. A migration must:
   - set the mode on every session;
   - read the mode back before the first prompt;
   - refuse to run a turn if the mode cannot be confirmed.
3. **What would be removed.** In `bounded_execution.py`:
   - the per-CLI stream parsing;
   - `cli_metadata` / `model_turn_observed` for these two CLIs;
   - the Codex and Claude parts of `stream_tool_events`;
   - the Codex permission hook and Claude settings plumbing that ACP's per-call requests replace.

   The delivery evidence from #1439 becomes "an ACP prompt result arrived". The stall watch from #1430 reads ACP `tool_call` updates, as it could for Grok.
4. **Costs.**
   - Size: 858 MB of bundled agent runtimes.
   - Two more pinned npm dependencies that Still would provision, as it does Node and cloudflared.
   - Adapter releases follow the CLIs closely (both published on 2026-12-03).
   - Until migration is complete, the CLIs run through two paths: the current CLI path and ACP.

## Decision

**Adapt: go, behind a migration issue.** Adopt the official ACP adapters as the Codex and Claude Code transport, behind Still's existing `acp_client`, with Still-side guards:

- the mode is set and confirmed per session;
- `allow_once`/`reject_once` remain the only answers to a permission request;
- the isolated home and token handling stay as they are today;
- `auth/status_update` is handled.

This is not a switch now. The migration is #1475, which needs its own issue-level plan and escalated review, because it changes how consequential actions reach Still's approval path (sandbox and approval semantics).

## Migration outline

1. Provision pinned adapter versions the way Still provisions its own runtimes (#1404 for Grok). Health-check them with an ACP `initialize`.
2. Add Codex and Claude Code as ACP engines next to the current CLI engines, selected per route. Keep the current path as rollback.
3. Guard each session: set the mode, read it back, and refuse if it is not the expected one. Handle `auth/status_update`. Map usage-limit and sign-in errors from ACP error `data` (the #1421 pattern).
4. Measure parity in a Harness² sweep against the current path (#1429 scenarios plus the #1430 stall scenarios). Switch the default only on parity.
5. Remove the per-CLI parsing once the ACP path is the default and the rollback window has passed.

Not tested yet and required before switching: Still's MCP bridge tools inside an ACP session for these two adapters, cancellation, and the usage-limit and signed-out errors.

## Evidence class

Local operating observation on the owner's Mac (a few authenticated turns), plus the adapters' published metadata. Not a parity measurement, and nothing here is a claim about live Still behavior.
