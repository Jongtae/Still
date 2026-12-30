<div align="center">

<pre>
   ________________   __ 
  / __/_  __/  _/ /  / / 
 _\ \  / / _/ // /__/ /__
/___/ /_/ /___/____/____/
</pre>

**Change your AI. Keep your assistant.**

An open-source personal assistant on your own computer.

[![Latest release](https://img.shields.io/github/v/release/Jongtae/Still?sort=semver&label=release)](https://github.com/Jongtae/Still/releases) [![CI](https://github.com/Jongtae/Still/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/Jongtae/Still/actions/workflows/validate.yml) [![macOS | Linux | WSL2 limited](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20WSL2%20limited-555)](docs/QUICKSTART.md) [![License: AGPL 3.0](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](LICENSE)

[English](README.md) | [한국어](docs/i18n/README.ko.md) | [简体中文](docs/i18n/README.zh-CN.md) | [日本語](docs/i18n/README.ja.md)

[Try it](#quick-start) · [What it does](#what-it-does-today) · [Your data](#what-stays-yours) · [Give feedback](#documentation) · [Engineering](https://jongtae.github.io/Still/engineering/index.html)

</div>

<!-- readme-parity:v1 -->

<!-- readme-section:hero -->

## Why start over with every new AI?

**Still keeps your memory, ongoing work and permissions on your computer, separate from the AI doing the work.** Connect Codex, Claude Code, a model API or Ollama. The worker can change; the assistant's context stays with you.

<p align="center">
  <img src="docs/assets/readme/demo/demo-v5.en.gif" width="800" alt="Edited real conversations: remembered coffee preferences, an F1 model search continued on Amazon, a bean recommendation and a post-login cart reply.">
</p>
<p align="center"><sub>Edited from real Telegram and browser recordings. <a href="docs/assets/readme/demo/README.md">Recording notes</a>.</sub></p>

<details>
<summary>See the actual model-switch conversation</summary>

After a switch to Claude Code, the user asks about yesterday's shopping. After a switch to Codex, they say “take the Spam out.” Still follows the same conversation.

<p align="center">
  <img src="docs/assets/readme/ai-switch/ai-switch-conversation.png" alt="Three Korean Telegram excerpts: after switching to Claude Code, the assistant recalls the previous cart conversation and asks for sign-in; it then reports one CJ Spam Classic 200 g and some unverified steps; after switching to Codex, it reports removing the Spam and leaving 22 items.">
</p>

The sign-in link is cropped out and the name is blurred. [Open full size](docs/assets/readme/ai-switch/ai-switch-conversation.png) · [Recording manifest](docs/assets/readme/ai-switch/manifest.json).

*This is an edited owner session, in Korean. It shows conversation continuity, not independent verification of cart changes or release-wide repeatability.*

</details>

<!-- readme-section:try-today -->

## Quick start

You need **macOS, Linux or Windows with [WSL2](docs/QUICKSTART.md#windows-wsl2)**, and one AI: Codex, Claude Code, an API or a running Ollama server. AI subscriptions and API usage are separate from Still.

Inspect the [pinned installer](https://github.com/Jongtae/Still/blob/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh), then run it in a macOS or Linux terminal, or inside Ubuntu on WSL2:

```sh
curl -LsSf https://raw.githubusercontent.com/Jongtae/Still/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh | sh
```

Choose your AI in the terminal, then talk to Still there or at [http://127.0.0.1:8787/](http://127.0.0.1:8787/) on the same computer. **Email, a calendar and a messenger are optional.** For remote requests and scheduled work, keep `agentos start` running and the computer awake.

<details>
<summary>Prefer Homebrew on an Apple silicon Mac?</summary>

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

For Intel Macs, use the one-line installer above. The command is still called `agentos` for compatibility; it starts Still.

</details>

**Release status:** both installers install **v0.11.0** (2026-12-29), built from the tagged main commit. The demo and the everyday-use image come from real sessions and are not release-specific end-to-end validation; the architecture figure is product direction. See the [release manifest](docs/release-manifest.json) for the release's exact coverage and evidence limits.

AI setup, a first task, Telegram, background service, Windows limits, updates and removal: [QUICKSTART](docs/QUICKSTART.md).

<!-- readme-section:capabilities -->

## What it does today

| What you want | What Still provides |
| --- | --- |
| Continue without explaining again | Uses saved memory and earlier context. You can inspect and correct it. |
| Use a different AI | Switch with `/ai`; memory and work records stay. |
| Work with your own information | Folders, Google Drive, Google Calendar, Gmail search and separately authorized mailbox organization. No Gmail sending. |
| Get help on a website | Browser tools for sites you sign in to. Compatibility varies by site and platform. |
| Change your mind while it works | Ask something else or correct the request during a task. |
| Talk where you prefer | Terminal, browser, Telegram, and Slack or Mattermost direct messages. |

Still is in active development, and results vary with the model, permissions and website. [Product status](docs/product-status.en.md) separates what is implemented, observed and planned.

<!-- readme-section:ownership -->

## What stays yours

The AI does the work. Still keeps what should not disappear when you change it: **memory and context, unfinished work, permissions and approvals, and the record of what ran.**

**Local-first is not local-only.** An external AI receives the conversation and context a request needs. Connect only the folders and accounts you intend to use.

### Permissions and payments

- Connected folders are read-only unless you grant write access. Connecting a service does not mean every change asks again.
- **Payments require per-action approval by default. Payment autonomy is off by default.** If you turn it on, work you commanded or accepted has **no amount, period or per-connection caps**. Its inclusion in the release is not evidence of a verified live payment or securities order.
- Each task records what information was used and where it went.
- Enter passwords and tokens only in the dedicated inputs, never in chat.

Read [permissions and payments](docs/guide/permissions.en.md) before turning payment autonomy on, and [security and secret handling](.github/SECURITY.md).

<!-- readme-section:presence -->

## How it works

Still separates the assistant's durable state from the AI executing a request, so one conversation continues when the AI or a tool changes. [Engineering](https://jongtae.github.io/Still/engineering/index.html) and [Research & Evidence](https://jongtae.github.io/Still/engineering/index.html#research) explain the design, code and experiments.

<details>
<summary>Explore the architecture and product direction</summary>

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/readme/presence-overview.en.narrow.svg">
  <img src="docs/assets/readme/presence-overview.en.svg" alt="Product-direction diagram: owner goals, memory, preferences and permissions inform professional perspectives and the decision model, while one assistant relationship continues across the work.">
</picture>

This figure describes the intended design, not an observed run or a claim that every illustrated role is a shipped specialist agent. [Architecture](docs/personal-agentos-architecture.en.md) · [Presence](docs/presence-experience-contract.en.md) · [Why Still exists](docs/VISION.md).

</details>

<!-- readme-section:conversation -->

## Everyday use

*Excerpts from real Telegram sessions (Korean interface), arranged with short scene notes.*

A cart reply is not an independent account-state check; adding to a cart and paying are different actions.

<details>
<summary>See more real conversation excerpts</summary>

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/readme/readme-examples-v4.en.png">
  <img src="docs/assets/readme/readme-examples-v4.en.png" alt="Real Telegram excerpts with scene notes: remembered coffee taste, an F1 search continued on Amazon, and a reply reporting Jardin Espresso Blend 500 g, quantity one, in the cart.">
</picture>

</details>

<!-- readme-section:more -->

## Documentation

[QUICKSTART](docs/QUICKSTART.md) · [Product status](docs/product-status.en.md) · [Documentation map](docs/README.md) · [Contributing](.github/CONTRIBUTING.md) · [Contributor onboarding](docs/contributor-onboarding.en.md) · [Acknowledgements](docs/acknowledgements.en.md)

**Tried it?** Tell us where you got stuck, what you had to explain twice and what you would ask again tomorrow, in the [feedback form](https://github.com/Jongtae/Still/issues/new?template=feedback.yml) or [Discussions](https://github.com/Jongtae/Still/discussions). Do not post credentials, private documents or sign-in links. Report security issues through [SECURITY.md](.github/SECURITY.md).

<!-- readme-section:license -->

## License

[AGPL-3.0-only](LICENSE). The Still name and logo follow [TRADEMARKS.md](docs/TRADEMARKS.md).
