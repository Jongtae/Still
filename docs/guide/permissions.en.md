# Permissions, payments and scheduled work

[Quick start](../QUICKSTART.md) · [Connections](connections.en.md) · [Operations](operations.en.md) · [Security and secret handling](../../.github/SECURITY.md)

This guide describes what Still may do with what you connect. The rules behind it are in the [Owner Control Contract](../owner-control-contract.en.md).

## Folders and information

- **Folders.** Connected folders are read-only unless you grant write access. A broad folder such as your home folder can be granted as a read folder after one confirmation in Settings on this computer; credential and system locations stay refused.
- **Changes.** Authorization rules differ by action. Connecting a service does not mean every change has a separate confirmation.
- **Your own information.** Your notes, memories and answers reach your chosen AI and you as written. Only stored secret values and credential-shaped text are masked. A configured direct-API model reads your documents without a separate consent.
- **Web pages.** Your AI reads public web pages at any public address. Addresses on your computer or local network, and addresses carrying a password or token, are refused.
- **Information-use record.** Still keeps one for each task. It names where your information went, including to a remote AI, and the request the task ran for.
- **Remote services.** Connecting one does not put that service's data retention under Still's control.
- **Passwords and tokens.** Use the dedicated credential inputs, not chat messages.

## Payments

**Payments require per-action approval by default. Payment autonomy is off by default.** Leave it off for a first trial.

If you explicitly turn it on, your AI may make payments and money movements without asking each time for work you commanded or accepted. For that work, payment autonomy has **no amount, period or per-connection caps**; only a standing delegation carries them.

A command you typed keeps its authority for the scheduled or conditional work set up to carry it out, such as a watch or a stop condition, until that work ends or you stop it.

### Standing delegations

Work Still or your AI starts on its own pays only under a **standing delegation**. That covers the look back, the daily plan, a line's periodic account, and a condition check you did not accept. Without a covering delegation such work never pays.

- You set one in Settings on this computer, or by confirming its exact draft.
- It names the kinds of action, the connected accounts, an optional amount limit per action and an end.
- You can list, narrow and revoke delegations in Settings. The change applies to the next action.
- Neither your AI nor a scheduled run can create, widen or extend one.

### What has been verified

Including payment autonomy in a release is not evidence of a verified live payment or securities-order journey. See the [release manifest](../release-manifest.json) before using it.

## Scheduled work

**Scheduled work is listed under the request it came from.** When one of your requests sets up recurring work, such as a daily briefing and its periodic report or the follow-up checks for a line you entrusted, Settings shows those schedules together under that request.

You can stop a request there. Its schedules are cancelled and it pays or orders nothing more, while its records and each task's information-use record stay.

A scheduled run you accepted may ask you to sign in in your paired conversation and then continues once. No scheduled run asks for a step approval.
