# Still product status

[Quick start](QUICKSTART.md) · [Operating guides](guide/operations.en.md) · [한국어](product-status.ko.md)

This page distinguishes **release coverage**, **newer source changes**, and **what was actually observed**. The table below carries its own date and revision. It is not an end-to-end test report.

## How to read the evidence

The [release manifest](release-manifest.json) records which changes a published build carries, the publication/package checks and the observations it does not claim. A merged implementation or passing fixture is not evidence of a live account operation. An owner recording establishes only what that recording shows, in its own environment and period. A design illustration establishes neither implementation nor operation.

Some original observations belong to the private predecessor `Jongtae/agentos`. Their links and issue numbers retain that provenance; they are not public Still issues with the same number. See [name compatibility](still-name-compatibility.en.md).

<!-- readme-section:demo-recording -->
## What the README recordings show

The main demo is edited from seven Telegram/browser recordings made on 2026-10-11 and selected for public use on 2026-10-12. It shows coffee preferences, an F1 model search continued on Amazon, a recommendation and a post-login cart reply. The [demo record](assets/readme/demo/README.md) preserves source digests and selected segments.

These are **edited screen recordings**, not an independent account-state or payment trace. They do not identify a build and model or establish release-wide repeatability. The separate [AI-switch recording manifest](assets/readme/ai-switch/manifest.json) documents conversation continuity across worker changes; that is not independent verification of every reported cart effect.

<!-- readme-section:status -->
## Stable and experimental features

This table is checked against `main` at `db50da84` (2026-12-28), and its rows on upgrades, stops, approvals and scheduled rounds at `92a36e34` (2026-12-29). It is not an end-to-end test report.

- **Stable** means the feature is on the [release policy's compatibility surface](governance/release-policy.en.md#public-compatibility-surface): through 1.x an upgrade keeps the owner's state and setup for it working, and a break is a major release. It does not promise any model's answers, wording or a website's behavior.
- **Experimental** means it may change or go away in a minor release. Owner data it wrote is still kept. A feature with no named evidence below is experimental.
- **Class** is the highest [evidence class](development-constitution.en.md#c6-evidence-before-capability-claims) the named evidence reaches: 2 static/schema, 3 mock/fixture, 4 local deterministic, 6 sandbox world. No row has class 7 or 8: no stable row rests on an observation on an owner's machine or at a live service.

The names stay for all of 1.x: the `agentos` command (with `still` as an equal command), the data folder and the `AGENTOS_*` variables ([name compatibility](still-name-compatibility.en.md)).

| Area | Feature | Status | Class | Named evidence | Limit |
| --- | --- | --- | --- | --- | --- |
| Install and keep your data | Installer, Homebrew, `agentos` and `still` commands; macOS, Linux, Windows through WSL2 | Stable | 4 | `tests/test_install_script.py`; `.github/workflows/install-smoke.yml` (Linux and WSL2 jobs succeeded on 2026-12-28, the macOS jobs of that run were cancelled); the manifest's `observed` for each release | An owner-run Homebrew upgrade is not recorded. |
| | Upgrade keeps your data folder, restore, step back | Stable | 4 | `tests/test_upgrade_safety_net_2137.py` (every published release, with its schedules, entrusted lines, delegations and folder grants) | An upgrade of an installed copy is not recorded. |
| | Backup, restore, uninstall that keeps data | Stable | 4 | `tests/test_backup_scripts.py`, `tests/test_uninstall.py` | Backups leave out credentials, sign-in sessions and folder grants. |
| Memory | Saved facts, correction, undo, exact forget | Stable | 4 | `tests/test_memory_save_undo.py`, `tests/test_owner_forget.py` | How well it is recalled depends on the model. |
| | Memory export and import (Still bundles) | Stable | 4 | `tests/test_memory_interchange_38.py` | Bundles from other tools are not checked. |
| | Nightly look back, dream, lessons, topic pages | Experimental | 4 | `tests/test_owner_model_dream.py`, `tests/test_working_lessons.py` | Offline replay only; no live accuracy is claimed. |
| Talk to Still | Terminal and local web app (Settings) | Stable | 4 | `tests/test_terminal_surface.py`, `tests/test_settings_ui.py` | |
| | Telegram, Slack, Mattermost | Stable | 3 | `tests/test_telegram_transport_121.py`, `tests/test_slack_surface.py`, `tests/test_mattermost_surface.py` | No live-account observation is recorded. |
| | iMessage | Experimental | 3 | `tests/test_imessage_surface.py` | Checked on one Mac and one macOS version only (manifest 0.9.0). |
| | Stop and correct work you started | Stable | 4 | `tests/test_stop_ends_running_work_2214.py`, `tests/test_steer_running_work.py` | A change that needs no approval can leave a code run before a stop is read; a payment does not wait while Still judges whether a message is a stop. |
| Choose the AI | Pick and switch the Main AI (Codex, Claude Code, direct API) | Stable | 4, 6 | `tests/test_main_ai_routes.py`, `tests/test_main_ai_switch_2139.py`, `tests/test_subscription_engines.py`; sandbox `evals/records/1429-ai-switch/` | Answer quality differs by model and is not promised. |
| | Grok route, several AIs together | Experimental | 4 | `tests/test_grok_judgment.py`, `tests/test_combined_ai_1425.py` | No measurement shows combined use improves results (manifest 0.9.0). |
| Connections | Google Drive and Gmail reads, Gmail organizing, Calendar changes | Stable | 3 | `tests/test_gmail.py`, `tests/test_calendar.py`, `tests/test_google_drive_connect.py` | Gmail sending is not supported. |
| | Read folders, broad folder after one confirmation | Stable | 4 | `tests/test_folder_grants.py`, `tests/test_broad_folder_grants.py` | |
| | MCP servers you confirm | Stable | 3 | `tests/test_mcp_setup.py`, `tests/test_mcp_sdk_bridge.py` | |
| | Work mode and declared intranet hosts | Stable | 3 | `tests/test_work_mode.py` | Not an air gap. |
| | Browser on macOS (WebKit, saved sign-ins) | Stable | 3 | `tests/test_browser_webkit.py` | No claim about any website; real-engine tests run only on a Mac with `AGENTOS_REAL_BROWSER_TESTS=1`. |
| | Browser on Linux (Chromium), phone sign-in handoff | Experimental | 3 | `tests/test_linux_browser_setup.py`, `tests/test_browser_worker_chromium.py`, `tests/test_phone_input.py` | No real Ubuntu desktop session or live phone sign-in is recorded (manifest 0.6.0). |
| | Other AI agents over A2A | Experimental | 3 | `tests/test_a2a_peers.py`, `tests/test_a2a_compatibility.py` | No real external agent is recorded (manifest 0.6.0). |
| Work and approval | Approval for consequential actions, exact and one-use, shown with what it covers | Stable | 4 | `tests/test_action_bound_approvals_619.py`, `tests/test_approval_says_what_2125.py`, `tests/test_approve_together_2223.py`, `tests/test_ended_approval_asked_again_2206.py`, `tests/test_declined_step_2293.py` | A no holds within the same request; a changed form or page state is a different step. |
| | Payment needs your approval for each action | Stable | 3 | `tests/test_payment_autonomy_662.py` (fake transports) | No live payment is recorded. |
| | Payment autonomy mode | Experimental | 3 | `tests/test_payment_autonomy_662.py` | No live payment or securities order under it is recorded (manifest 0.6.0, 0.10.0). |
| | Shopping and carts on real sites | Experimental | 6 | the shop sandbox runs recorded in the manifest's 0.9.0 `not_claimed`; `tests/test_eval_world_shop.py` | Results depend on the site and the model; correct work is sometimes recorded as partly done (#2262). |
| | Reminders and accepted preparations (edit, pause, resume, restore) | Stable | 4 | `tests/test_preparations.py`, `tests/test_restore_recent_cancelled_1542.py` | Whether a scheduled round did its job is a model judgment and can be wrong. One day of live runs showed no false completion; earlier versions often judged finished rounds as unfinished. |
| | Daily prepare-ahead plan and nightly proposals | Experimental | 4 | `tests/test_day_plan_780.py` | Quality is not measured on a live instance (manifest 0.7.0). |
| | Bundled skills, installed skills, skill and package manifests | Stable | 2, 4 | `tests/test_manifests.py`, `tests/test_agentpackage_v01_schemas.py`, `tests/test_skill_supply.py` | A public marketplace and running arbitrary third-party packages are not offered. |
| Entrusted work | Entrusted lines that read, research and report; pieces, accounts, stop | Stable | 4 | `tests/test_entrusted_lines_798.py`, `tests/test_line_pieces_938.py` | Not measured over several days on a live instance (manifest 0.8.0). |
| | Standing delegations and loss caps: set, list, narrow, revoke | Stable | 4 | `tests/test_standing_delegations_1704.py`, `tests/test_delegation_caps_1832.py` | What orders they allow is the next row. |
| | Automated trading: lines that place orders, condition checks, rehearsal | Experimental | 4 | `tests/test_condition_check_orders_1194.py`, `tests/test_line_rehearsal_1274.py`, `tests/test_protective_orders_1851.py` | Simulated replays only; no trading result and no live order under the current authority path is recorded (manifest 0.10.0). |

Not offered: native Windows ([#33](https://github.com/Jongtae/Still/issues/33)), a public agent marketplace, running arbitrary third-party packages. Source for the manifest rows: the `carries`, `observed` and `not_claimed` fields of the [manifest](release-manifest.json). For procedures use [connections](guide/connections.en.md), [workplace](guide/workplace.en.md) and [platforms](guide/platforms.en.md).

### Historical first-user audit — not today's capability list

The following table preserves the predecessor synthetic first-user audit [#472](https://github.com/Jongtae/agentos/issues/472), with injected transports; **live provider operation was not run**. Its failures and successes describe that earlier audit, not the latest release. Later fixes do not retroactively upgrade its evidence class, and old open-item wording is not an assertion that the same defect remains open today.

| Area | Evidence recorded in that audit |
| --- | --- |
| Install/start/restart | Local deterministic first-use path passed; clean-machine Homebrew/launchd operation was a separate gate. |
| Files | Synthetic **pass-with-friction**: quoted summary/save/reuse wording worked; natural save phrasing missed (#481). |
| Mail | Synthetic **pass-with-friction**: connect, re-auth, search and resume worked; reading a found mail in conversation remained a gap (#473, #478). |
| Calendar | Synthetic **pass-with-friction**: draft/create/correct/cancel/approve paths were tested; query and draft-approval gaps remained (#475, #482, #483). This is the historical draft design. |
| Research | Synthetic **pass-with-friction**: sourced known/unknown output worked; recommendation wording and post-file requests misrouted (#448, #474). |
| Memory | Synthetic **pass-with-friction**: remember, inspect, correct and held candidates worked; deletion was web-only (#479). |
| Honest results | The recorded Telegram/save fixes and remaining web/delegation gaps belonged to predecessor issues #476, #488, #489, #490, #493 and #494. |
| Agent distribution | Schemas and contracts existed; arbitrary third-party package execution and a public marketplace were not demonstrated. |

There is **no current claim** of autonomous purchasing, arbitrary computer use, universal web verification, live inventory/checkout verification, arbitrary third-party package execution or a public agent marketplace.

<!-- readme-section:release-illustrations -->
<a id="published-release-journey-illustrations"></a>
## Historical journey illustrations

These reconstructed v1 file and calendar scenes explain journeys with simulated services. They are not live-account screenshots or current setup instructions. In particular, the depicted Calendar draft/approval flow predates the API-based path described above.

![Historical reconstructed synthetic v1 calendar and file journeys](assets/readme/hero.en.png)

![Historical synthetic first-user journeys](assets/readme/scenes.en.png)

<!-- readme-section:everyday-scene -->
## Product direction

<!-- capability:illustrative-product-direction -->

> **Product direction — not a current capability claim.**

> **You:** “Find our usual detergent or a suitable alternative, compare the full cost, and prepare the purchase. Ask before placing the order.”
>
> **Still:** gathers the allowed context, researches the options, separates what is known from what still needs verification, prepares the next step, and stops at the approval boundary.

**This scene is illustrative product direction, not a claim that autonomous shopping or checkout is shipped today.** A plausible conversation or a successful isolated action is not proof of the whole purchasing journey.

<!-- readme-section:delegation-flow -->
## Control during delegated work

The intended pattern is useful work under the owner's authority, followed by an honest account of the result. Current policy does **not** require the same confirmation before every write: owner-AI memory saves, authorized Calendar changes, third-party memory proposals and payments have different rules. The [Secretary Agency](secretary-agency-contract.en.md), [Owner Control](owner-control-contract.en.md) and [execution](assistant-execution-contract.en.md) documents define those distinctions. A requirement in a contract is not proof that every integration enforces it.

<!-- readme-section:chatbot-difference -->
## The design choice, without a market-wide comparison

Still aims to keep owner state independent of the AI doing the work. Evaluate that claim by asking whether a model change preserves the relevant memory, open work and permissions; whether the user can inspect and correct them; and whether reported effects match what happened. This is a testable design goal, not a claim that all hosted assistants retain only chat logs or that other products lack these capabilities.

<!-- readme-section:under-the-hood -->
## Architecture and ownership

The architecture separates these responsibilities:

`Owner · Context · Memory · Artifact · Capability · Runtime · Grant · Work · Event · Evidence`

The [owner-control contract](owner-control-contract.en.md) defines inspection, data and destination choice, bounded actions, revocation and portable owner state. Backup/restore excludes credentials, sign-in sessions and folder grants; those must be reconnected. Local installation does not mean external AI processing or remote service retention is under local control.

For future installable agents, `downloaded != installed != enabled != connected != authorized-for-action`. Package and marketplace designs remain subject to implementation and isolation evidence. Read the [concepts](concepts/README.md), [architecture](personal-agentos-architecture.en.md) and [platform foundation](agent-distribution-platform-foundation.en.md) for the rationale and requirements, not a list of shipped integrations.

<!-- readme-section:release -->
## The published release

**The Homebrew package installs the newest published release, `v0.10.0` (2026-12-27), from its tagged main commit.** The [release manifest](release-manifest.json) records source coverage and local installed checks.

The recorded tag commit is `6d26edfdaeb2f1204dc877d62fa9f9e25cf3059b`. Its archive digest and macOS formula checks do not establish live Google, messenger, shopping or reboot behavior. The owner-installed upgrade is not recorded for this release. See [Quick start](QUICKSTART.md) for the one-line installer, or use Homebrew on Apple silicon:

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

Publication follows the [release procedure](release.en.md); this page does not publish a build.

<!-- readme-section:license -->
## License

The code uses [AGPL-3.0-only](../LICENSE). The name and logo follow the [trademark notice](TRADEMARKS.md). Consult those texts for their terms.

<!-- readme-section:development -->
## Development and verification

Repository issue/branch/PR automation builds Still; it is not an end-user runtime capability. Start with [contributor onboarding](contributor-onboarding.en.md) and [CONTRIBUTING](../.github/CONTRIBUTING.md). CI establishes the checks it ran on its recorded revision, not the success of an unobserved owner task. Update this page from named implementation and evidence records, and update the Korean edition in the same change.
