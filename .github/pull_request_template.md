## User outcome

## Runtime impact

## Goal / authority

Issue, active delivery-plan iteration, declared authority, dependencies, and non-goals:

## Constitution / specification alignment

Relevant [Development Constitution](../docs/development-constitution.en.md) principles, product spec/contract, and architecture decisions:

## What changed

Optional for model-facing prompt, judgment or bundled-skill text edits: change table (`file | sentence | change | origin`) and contradiction pass across worker, planner, judgment, the relevant skill and the contract the text restates.

## Existing solutions review (Adopt / Adapt / Build)

Required before non-trivial implementation that introduces or replaces a component, abstraction, integration, dependency, framework, or commodity infrastructure. Look outside first: standards, platform facilities, official SDKs and maintained OSS; use a good external source when one covers the need. An internal candidate counts as reuse only when it already follows that solution. Adding a case, exception or list entry to existing Still machinery is `Build`, not `N/A`. For a data/content change, or a bug fix that introduces none of those and adds no case to existing machinery, set the decision to `N/A` and give a concrete reason. The issue's own reuse section usually supplies these answers.

`decision:` holds exactly one word, `Adopt`, `Adapt`, `Build` or `N/A`, with no explanation after it; put the reasoning in the other fields. Check the body before opening the PR: `python3 scripts/verify_reuse_review.py body.md`.

- problem/boundary:
- standard-library/platform candidates:
- official SDK/reference/standard candidates:
- mature open-source/framework candidates:
- internal repository candidates:
- search evidence (paths/symbols/docs checked):
- maintenance/security/supply-chain fit:
- licence fit:
- runtime/deployment/compatibility fit:
- decision: `Adopt / Adapt / Build / N/A`
- why rejected candidates are insufficient:
- Still-owned policy/authority boundary kept outside the dependency:
- N/A reason:

## Authority / threat model

What owner data, Grants, packages/runtimes, filesystem scopes, network destinations, secrets, external recipients/actions, or human gates are involved?

## AgentPackage / runtime delta

Complete when package/runtime/distribution behavior changes; otherwise write `N/A`.

- exact package/runtime/schema revision or digest:
- permission / owner-data scope delta:
- external network / data-destination delta:
- Memory read / MemoryCandidate behavior delta:
- Event / background-subscription delta:
- secrets / connector delta:
- cost / time / resource-budget delta:
- consequential-action / approval delta:
- dependency / sandbox delta:

## Supply-chain / trust evidence

Complete when relevant; otherwise write `N/A`.

Publisher identity, signature/integrity, provenance/SBOM, static verification, behavioral/conformance evaluation, advisories/revocation/quarantine, and what each signal does **not** prove:

## Lifecycle / recovery impact

Install, staged health check, enable/disable, update, rollback, quarantine, uninstall, restart/recovery, and owner Artifact/Evidence preservation impact:

## README / localization impact

Complete when any public README or README visual changes; otherwise write `N/A`.

- canonical `README.md` changed:
- `docs/i18n/README.ko.md`, `docs/i18n/README.ja.md`, `docs/i18n/README.zh-CN.md` updated for semantic/structural parity:
- illustrative product direction vs current supported slice remains explicit:
- embedded-text visuals are language-neutral or localized:
- `python3 scripts/verify_readme_localization.py`:

## Validation

Positive tests, negative authority/security tests, schema/conformance tests, recovery/idempotency tests, and repository-required validation:

## Evidence class / operating validation

Name the class from [C6](../docs/development-constitution.en.md#c6-evidence-before-capability-claims): design, static/schema, mock/fixture, local deterministic, connection check, sandbox world, local operating observation, live external observation. Do not claim a stronger class than observed.

## Evidence and completion audit

Map each acceptance criterion to merged artifacts, required CI, and any risk-triggered review artifacts. Do not mirror GitHub status into trackers, the roadmap or ledgers. Do not treat a local test, signature, package manifest, closed issue, branch, or PR alone as completion.

## Delegation

Requested / accepted / observed model settings and exclusive file ownership when delegation was used; otherwise write `N/A`.

## Escalated review (Codex)

- material security/authority boundary changed: `yes / no`
- trigger, if yes: filesystem/network/secret/connector/runtime authority; OAuth/credential boundary; consequential-action approval; sandbox/isolation/privilege; private-data egress/recipient; package/supply-chain trust or install/update authority; canonical owner-state/authority ownership; weakened/removed safety invariant
- escalated review required: `yes / no`
- Codex review of the exact final head and each finding's disposition (fixed / answered), if required:
- negative tests that hold the triggering boundary, if required:
- Codex reviewed the exact final head (asked once after remediation): `yes / N/A`
- post-review remediation changed the triggering boundary or introduced a new trigger (decides only an additional human or specialist re-review): `yes / no / N/A`

Do not mark review required solely for final closeout, ordinary recovery that preserves authority semantics, UI/conversation/Settings work, non-authority bug fixes/refactors/docs, or tracker/ledger reconciliation. When review is not required, the Codex review is advisory: do not wait for it or answer its findings before merging. When review is required, it is the Codex review of the exact final head (Development Constitution, *Escalated review*); record it as a Codex review, not as independent review. Note a human non-author review here if one also happened.

## AI assistance and accountability

- accountable human submitter:
- AI tools / roles used (optional; any tool or none):
- self-review findings and remaining risks (a second model run by the author is self-review, not independent review):
- this PR does not itself authorize a release:

## Data and security impact

## Known limitations / follow-up

## Historical authority / migration

If this supersedes or extends a prior contract, identify it and explain why the old evidence remains historically accurate rather than being retroactively widened.

Closes #
