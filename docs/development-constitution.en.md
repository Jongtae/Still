# Still Development Constitution

## Status

This is the canonical development-constitution layer for repository work. It defines durable engineering principles that every new specification, plan, issue, implementation and review must preserve unless the owner explicitly changes the constitution in a dedicated governance issue.

It adapts useful patterns from spec-driven development and explicit state/authority governance. It is a **development process contract**, not a Still runtime dependency and not evidence of live autonomous operation. It is tool-agnostic: humans and every coding assistant are bound by it whether or not that tool recognizes a repository-specific instruction filename.

## Development sequence

Every material product change should progress through:

`Constitution → Spec → Authority/Threat Model → Plan → Tasks → Implement → Verify → Converge`

- **Constitution**: confirm the change does not violate durable product/security principles.
- **Spec**: after checking whether an existing contract, standard or concept already covers the behavior (C15), state owner outcome, behavior, boundaries, non-goals and acceptance criteria without prematurely selecting an implementation.
- **Authority/Threat Model**: state what data, permissions, runtimes, packages, networks, secrets and external effects are involved; identify abuse/failure paths.
- **Plan**: perform the Existing Solutions Review (already required before the proposal itself, see C15), then choose architecture, compatibility/migration strategy, implementation sequence and evidence plan.
- **Tasks**: create bounded issue-linked work units with dependencies and explicit stopping rules.
- **Implement**: change only the activated bounded goal, preserving existing state/evidence. Per C16, implementation removes blockers or improves orchestration of the owner's AI; it never scripts a specific owner request.
- **Verify**: map every acceptance criterion to current automated/operating evidence, including negative tests where authority/security is involved.
- **Converge**: reconcile contradictions, stale docs/plans, open findings and current GitHub state before merge/closeout; use escalated review only when the risk-based escalation policy below applies.

Issue creation, planning documents, or passing local tests alone do not activate or complete a goal.

## Constitutional principles

### C1. One owner, one durable personal state

Canonical owner Context/Memory, Grants, Work state, Artifacts, approvals, Evidence and recovery belong to the owner-controlled Still domain. A model, AgentPackage, runtime, connector, Registry, Marketplace or development framework must not silently become the source of truth for that state.

### C2. The kernel is agent-independent

Product UX may present installable agents, but kernel semantics are Owner, Context, Memory, Artifact, Capability, Runtime, Grant, Work, Event and Evidence. No feature may require a particular agent framework merely to preserve owner state or authority semantics.

### C3. Install is not authorization

`downloaded != installed != enabled != connected != authorized-for-action`.

Installing, updating, enabling, connecting or discovering a package does not imply action authority. Grants come from current owner/policy decisions and are evaluated for the exact Work/resource/action/destination/revision as required by the contract.

### C4. Minimum authority and explicit external boundaries

Packages, runtimes, tools, connectors and nested agents receive only task-required authority. File, network, secret, external-recipient and consequential-action boundaries are explicit. Read authority never silently implies write/delete/send/privilege/payment authority.

Owner decision 2026-11-14 ([#817](https://github.com/Jongtae/Still/issues/817)) narrows this principle for the owner's own data and requests on the owner's device: there, C17 decides, and only its three retained cases justify a restriction. C4 is unchanged for packages, connectors, delegated runtimes, nested agents and other people's agents, which still receive only task-required authority.

### C5. Context is not automatic Memory

Task Context is bounded and attributable. Complete conversation history or package-local state does not automatically become canonical owner Memory. Third-party durable-memory writes are candidate/review based unless a separately reviewed policy explicitly permits more. One such policy is recorded: by owner decision 2026-09-30 (GOV-ASK-LESS-01, [#918](https://github.com/Jongtae/agentos/issues/918) slice a), the owner's own chosen AI (the Work's worker and the owner-model upkeep) saves a fact directly as current Memory, and the owner can undo it exactly; package tools, delegated specialists and other third parties still write candidates. Owner decision 2026-11-17 ([#955](https://github.com/Jongtae/Still/issues/955)) changes how the owner is told. There is no standalone notice. The reply that saved the fact says in passing what it will keep in mind, and an answer that a remembered fact later shapes mentions it in the owner's terms. Every saved fact stays listed in the owner's records. The owner can undo a save exactly by asking: the value leaves use and the value it replaced, if any, is current again. A save made with no reply, such as owner-model upkeep, is told the next time it shapes an answer.

### C6. Evidence before capability claims

Designs, issues, mocks, fixtures, signatures, static scans, local tests, CI and live operating observations are different evidence classes. Claims must name the exact evidence class. This is the one list other documents link to (owner decision 2026-12-10, #1799):

1. **design**: an issue, plan, contract or design note;
2. **static/schema**: schema validation, signatures, static scans, document checks;
3. **mock/fixture**: a test against a test double or recorded fixture;
4. **local deterministic**: a local test or CI run on a recorded revision;
5. **connection check**: an authenticated health or connection check against a real service;
6. **sandbox world**: a real AI against a local simulated site or service;
7. **local operating observation**: the product running on the owner's machine, observed;
8. **live external observation**: an observed effect at a real external service.

 A package listing, successful install, or passing mock does not prove live safe operation.

### C7. Exact revision and provenance

Security- or behavior-relevant evidence identifies exact code/package/runtime revision where possible. Package/update work must record digest/version and permission/data/egress changes. Mutable names such as `latest` cannot serve as completion evidence.

### C8. Recoverable and idempotent Work

Long-running Work must have bounded ownership/lease, cancellation, checkpoints, retry limits and recovery semantics appropriate to the capability. Restart or retry must not duplicate consequential external effects. Failures remain explicit rather than being rewritten as completion.

### C9. Trust is multidimensional

Publisher identity, signature/integrity, build provenance, static validation, behavioral conformance, permission risk, incident history, popularity, user reviews and curation are separate signals. `Verified` must always state what was verified. Popularity never grants permission.

### C10. Safe update, rollback, disable and removal

An update that expands permissions, data destinations, memory/background behavior, dependencies, budgets or consequential actions requires new authority. Failed updates preserve/recover a known-good state where supported. Disable/quarantine/uninstall removes package authority without deleting owner-owned Artifacts or retained Evidence unless an explicit owner data-deletion decision says otherwise.

### C11. Framework and runtime replaceability

Spec Kit, BuilderMethods Agent OS, Open Still-style governance, Ruflo, MCP, A2A, Codex, Claude Code or future frameworks may contribute patterns/adapters. None gains implicit authority over Still kernel state merely because the repository uses or supports it.

### C12. Historical authority is immutable evidence

Closed/historical contracts describe what was authorized and proved at that time. New architecture extends them through successor issues/contracts. Do not retroactively widen old scopes to make a new feature appear previously implemented.

### C13. No automatic successor selection

Completing a substep or program does not authorize the next feature. Only an explicitly owner-activated goal-ready issue/program may execute. Planned issue lists and roadmap order express dependency/intention, not standing execution authority.

### C14. Human gates remain real gates

Identity verification, MFA/CAPTCHA, legal/vendor agreement acceptance, payment, sensitive external-action approval, material product-policy expansion and other declared owner-only decisions cannot be simulated or silently bypassed to preserve automation. Payment requires per-action owner approval by default; an owner-turned-on payment autonomy mode replaces it while on (#662), with exact-action receipts and current revision checks.

### C15. Reuse first: Adopt → Adapt → Build

Unnecessary bespoke infrastructure is not a Still differentiator and must not be implemented by default. Before writing non-trivial implementation code that introduces or replaces a component, abstraction, integration, dependency, framework, protocol, SDK/client, authentication/OAuth flow, connector transport, parser, scheduler, storage/migration utility, schema validator, model-provider compatibility layer, agent-protocol bridge, or similar infrastructure, perform an **Existing Solutions Review**. Look outside first (owner direction 2026-11-03, [#612](https://github.com/Jongtae/Still/issues/612)): relevant standards and protocols, standard-library/platform facilities, official SDK/reference implementations, and mature maintained open-source frameworks/libraries. When a good external source covers the need, use it. Then search the repository for an existing Still component, adapter, utility, seam, fixture, or established pattern. An internal candidate counts as reuse only when it already follows the external solution found, or when the search found no suitable external candidate. Extending a Still mechanism that diverges from a good external solution is not reuse.

**The review also applies at proposal time.** Before proposing, recommending or recording a new design, contract, architecture element or loop, or a new component, integration or framework adoption, run the same review first. This covers recommendations made in conversation, design documents, contracts, issues and plans. Search standards and installed or official tools (their own `--help` or documentation is authoritative) and maintained external options first, then the repository's existing contracts and implementations. Present the proposal as **Adopt**, **Adapt** or **Build** with that evidence. A proposal made without this review is incomplete and must not be offered as the recommended next step. For a behavior-only specification, the review asks whether an existing contract, standard or concept already covers the behavior (**Adopt** or **Adapt** it) or a new specification is needed (**Build**); it does not select an implementation, which remains a Plan decision.

Use this decision order:

1. **Adopt** a relevant standard, standard-library/platform facility, official SDK, maintained reference implementation, or established protocol implementation when it satisfies the contract; or an existing Still implementation that already follows one.
2. **Adapt** a mature maintained open-source implementation behind a narrow Still-owned adapter when direct adoption would couple external semantics to kernel policy.
3. **Build** custom infrastructure only when no good external Adopt/Adapt candidate can satisfy the required behavior, authority boundary, deployment constraint, security requirement, compatibility need, or licence obligation.

**Adding a case is Build.** Adding a case, exception, error code, branch or list entry to an existing Still mechanism (a gate, classifier, guard, budget or approval path) is a Build decision, not Adopt and not `N/A`. The review states what the external standard or implementation does for the same problem, and why moving the mechanism toward it does not cover the case. When the mechanism was already patched for an earlier case of the same kind, the change names the structural cause and compares the mechanism with the external solution instead of adding the next case alone. When a change touches custom code that a good external source covers, it moves toward that source within its bounded issue instead of extending the custom code.

The issue or plan must record the standard/platform candidates, official/reference/standards candidates, mature OSS/framework candidates, the internal repository candidates and search evidence (and whether each follows the external solution), maintenance/security/licence/compatibility fit, the selected `Adopt / Adapt / Build` decision, and why rejected candidates are insufficient. A data/content change, or a bug fix that introduces no new component, abstraction, integration, dependency, or framework and adds no case to existing machinery, may record `N/A` only with a concrete reason; `N/A` is not a substitute for the search when implementation structure is changing. A preference for fewer dependencies, implementation familiarity, or the fact that custom code is possible is not sufficient justification for Build.

Reuse-first does **not** delegate Still sovereignty. Still continues to own canonical owner state, Context/Memory authority, Grants and approvals, capability mediation, data/egress policy, Work/Event/Evidence semantics, Artifact provenance, recovery and revocation. External libraries remain subordinate implementation details behind these boundaries and never gain authority merely because they implement a transport or protocol.

Reuse also carries supply-chain obligations: use exact supported versions where appropriate, review licence and provenance, track security/maintenance risk, keep replaceable adapters narrow, and define update/rollback behavior when dependency changes can affect authority or compatibility. Do not fork, vendor or copy an external project when a dependency or thin adapter provides the required behavior unless the issue records a concrete reason.

### C16. AI is the engine; Still orchestrates, it does not implement requests

Owner direction 2026-09-27 (#712). An AI is always the engine. The owner's chosen AI does the work of meeting the owner's needs as a secretary: a subscription CLI such as Codex or Claude Code, or a configured model API. It searches, reads, browses, reasons, writes and acts through its tools. Still never re-implements that work.

- **The decision model orchestrates.** Per request, it chooses which AI tool and model to use. It writes or adjusts the brief (goal, relevant owner context, completion criteria), evaluates the result, and re-delegates with an adjusted brief or a different worker when the goal is not met. Apart from the direct reply below, it does not execute the task itself, and it is not a rule engine.
- **The plan may reply from given facts.** Owner decision 2026-11-08 (#749): when the facts the decision model was already given fully answer a request that needs no tool, outside or current information, file or action, it may write that reply itself instead of delegating. It never acts, calls tools or claims effects; anything else is delegated.
- **Still code keeps only what an AI must not own.** That is canonical owner state, Grants and approvals, secrets, payment and consequential-action approval, budgets, Work/Event/Evidence, and recovery. Its other job is to **remove blockers** that stop the AI tools: approval layers that duplicate Still's own, login friction, rendering robustness, missing tool exposure, and wrong routing. It may also offer general-purpose assisting tools (below).
- **Never implement a specific owner request in code.** No per-task features (directions, carts, lookups of a particular kind), no site-, provider-, category- or task-named branches, and no request-specific guidance text in Still runtime code. When a request fails, fix the blocker or the orchestration decision, not the task.
- **Domain know-how lives in skill content, not in code.** Amended 2026-10-02 (#974). Domain and site know-how may ship only as explicit, inspectable, versioned skill content in an AgentPackage, with pinned identity and licence (#959–#961).
  - The owner's AI chooses whether to load it, and uses it through the same host capabilities and the same Work, authority and evidence paths.
  - Skill content cannot grant authority, change host behavior or certify an unobserved effect.
  - Core code never special-cases a particular skill by name or content. Bundled and installed skills differ only in how they are supplied and removed.
  - Only the model's own `skill_load` brings a skill's text into a Work. Core code never injects or selects skill text on its own.
  - Moving scripted behavior into another core module, or into text that core code injects on its own, is not compliance.
  - A site or domain skill that Still itself authors and bundles gets the same review as an external one. Its content must be a reusable method, not the script of one probe or evaluation scenario. Its PR states whether it generalizes or only makes a probe pass. The owner must be able to switch it off or remove it on its own before it ships.
- **General-purpose assisting tools are allowed.** Amended 2026-12-10 ([#1783](https://github.com/Jongtae/Still/issues/1783)). Still code may implement a tool that helps the owner's AI work on any request, such as a search over candidate plans, and offer it to that AI.
  - The tool is general. It works the same for every domain, site, provider, category and task, and its code and description name none of them.
  - The owner's AI chooses whether to use it. Still code never decides from the kind of request that the tool must run.
  - The tool grants nothing. It uses the same host capabilities and the same Work, authority, budget and evidence paths, and it cannot certify an unobserved effect.
  - C15 applies: adopt or adapt a known public implementation before building one.
  - A tool that serves only one kind of request is scripting the task and is rejected.
- **Prefer known, public code.** Adopt maintained public implementations and official tools (C15) over self-implementation. A custom Build needs a concrete unsupported contract.
- **Do not make the owner operate the machinery.** No context-reset commands, setup rituals or manual steps that an AI or Still could handle.

Every proposal and PR answers: *Which AI does the work here, and is this change removing a blocker or orchestrating, or adding a general-purpose assisting tool — or is it scripting the task?* Scripting the task is rejected.

### C17. The owner's machine is the owner's

Owner decision 2026-11-14 ([#817](https://github.com/Jongtae/Still/issues/817)), reviewed in program [#822](https://github.com/Jongtae/Still/issues/822). It applies to every install: everyone who installs Still runs it on their own device under their own control. It continues the direction of EGRESS-OPEN-01 ([Jongtae/agentos#826](https://github.com/Jongtae/agentos/issues/826), 2026-09-28), which removed the private-document egress rules for the same reason and replaced them with an information-use audit.

On the owner's device, work the owner asked for is carried out with everything the owner has connected. Owner data reaching the owner's chosen AI, the owner's own conversation or a local record is owner-authorized: it is never masked, withheld or re-asked, and it needs no repeated document-consent prompt.

This removes a consent policy; it does not hide a fact. When the owner's chosen AI runs remotely, the data physically leaves the device, and the information-use record names the actual recipient and route.

A security or authority restriction exists only where it stops someone other than the owner from controlling the assistant or the owner's assets:

1. a credential or secret leaving to a party the owner did not choose;
2. money or another irreversible external effect without the owner's approval or the owner's standing autonomy setting;
3. text from outside (a page, a mail, another agent) being taken as the owner's instruction.

Source text can inform a task. It never supplies owner authority and never widens the authorized recipient or action. This is the third case; it does not bring back blanket document-sharing consent.

A rule that withholds, masks, refuses or re-asks for any other reason is a defect. A new restriction must name which of the three cases it serves and show what it costs in answers and time.

Functional execution conditions are not restrictions in this sense: input validation, cancellation, finite execution budgets, an unavailable capability and recovery consistency. Each keeps a concrete purpose and a visible consequence for the owner, and a redundant check is removed.

These defaults stay as they are:

- payment autonomy is off until the owner turns it on;
- order and payment authority comes only from an **owner root** (owner decision 2026-12-08, [#1703](https://github.com/Jongtae/Still/issues/1703)). An owner root is either:
  - an **owner command**: what the owner asked for in a message the owner typed, or a supported button bound to the exact action. What a command covers is judged over the owner's own words, and outside content never widens it. A command stands for the work it asked for: until that work is done, until an end the owner gave, or until the owner narrows or revokes it. A command that asks for or accepts scheduled, recurring or conditional work stands as long as that work stands. Examples are accepting a Still offer, entrusting a line, or a watch or stop condition on a position. A repeating schedule with no end stands until the owner stops it; or
  - an **owner standing delegation**: a scope the owner set in the owner's own conversation or in Settings on this computer. It names what may be done, through which connected account or capability, and until when, with any amount limit the owner gives.

  Work that Still or the owner's AI creates to carry out a root records that one root and acts with the root's current authority. That covers a scheduled row, a line piece, a periodic account, a planner or resume row, and a run a condition check wakes. It never acts with more than the root allows, never past the root's end, and never after the owner narrows or revokes the root. Work Still starts on its own, such as the look back or the daily plan, has no command behind it. It may order or pay only under a standing delegation whose scope covers the action, and otherwise never pays. Every root follows the owner's payment autonomy setting: with autonomy off, each order or payment still needs per-action owner approval, which an unattended run cannot ask for. A scheduled execution never approves itself. Only the owner creates, widens or extends a root, through the authenticated owner-interaction path: a message the owner typed, a supported button bound to the exact scope, or Settings on this computer. The owner's AI, a run, a judgment, a package, a connector, another agent and outside text never do. A standing delegation set in conversation covers only what the owner's own words state.

  This one rule replaces the separate standing rules for line pieces (owner decision 2026-11-18, [#938](https://github.com/Jongtae/Still/issues/938), tracker [#973](https://github.com/Jongtae/Still/issues/973)), rows accepted from a Still offer ([#1027](https://github.com/Jongtae/Still/issues/1027)) and work set up in the owner's conversation for an entrusted line (owner decision 2026-12-07, [#1568](https://github.com/Jongtae/Still/issues/1568)). Each of those is work under a root. Accepting a Still offer, or entrusting a line, through a message the owner typed or a supported button, is an owner root. It covers what the offer or line described, and it stands while the accepted row or the line stands. This rule serves C17's second retained case. An owner command is the owner's approval, and a standing delegation is the owner's standing setting. Work with no covering root has neither, so it does not order or pay. The old per-row default cost real outcomes. Authority was judged again for each row an AI set up, so follow-up work for a command the owner gave could lose that command's authority. On 2026-12-08 a stop-loss condition fired twice on an open position, and no sell was sent because the follow-up row had been stored as the AI's own. The mechanism is [#1704](https://github.com/Jongtae/Still/issues/1704);
- only the authenticated owner-interaction path settles an approval: a message the owner typed, or a supported button bound to the exact action;
- stored secret values are kept out of text;
- forgetting does what the owner asked.

C3, C5's rule for third-party memory writes and C14 are unchanged, and so is C4 for everyone other than the owner. The first application of this principle is the program in #817: [#818](https://github.com/Jongtae/Still/issues/818), [#819](https://github.com/Jongtae/Still/issues/819), [#820](https://github.com/Jongtae/Still/issues/820) and [#821](https://github.com/Jongtae/Still/issues/821). #817 names what that program leaves as it is: the worker CLI and code-run sandboxes, the completion and goal judgments, tool budgets, and the blocking of loopback and private-network addresses. Changing any of those needs its own issue.

## Escalated review

Escalated review is a risk-based escalation control, not a default merge or completion gate.

It is required when a change materially changes one or more of these boundaries:

- filesystem, network, secret, connector or runtime authority;
- OAuth scopes or credential boundaries;
- approval semantics for consequential external effects;
- sandbox, isolation or privilege boundaries;
- private-data egress or external-recipient boundaries;
- package/dependency supply-chain trust or install/update authority;
- ownership of canonical owner state or durable authority; or
- a declared safety invariant that is being weakened or removed.

A work item does not require escalated review merely because it is final closeout, recovery work, UI/conversation/Settings work, a bug fix, refactor, documentation change, or tracker/ledger reconciliation. Recovery requires escalated review only when it changes one of the material boundaries above.

Outside an escalated review, the automatic Codex review is **advisory** (owner direction 2026-10-23, #264). A PR merges on its required CI without waiting for Codex and without a reply to each finding. A later finding that names a real product defect becomes a follow-up fix; other findings need no answer. A merged non-escalated change never gets a post-merge review program.

### How the escalated review is done

Owner direction 2026-10-22 (#195): Still has one maintainer, who is the accountable author of every change, so a human non-author reviewer does not exist. The escalated review is therefore the **Codex review**:

1. The PR records the boundary that triggered the review, its authority/threat model (data, Grants, destinations, abuse and failure paths) and the negative tests that hold it.
2. The automatic Codex review (`chatgpt-codex-connector`) reviews the exact final head. Every finding is fixed or answered on its thread with a reason. After remediation, Codex is asked once (`@codex review`) for the consolidated final head rather than once per push, so the merged head is always one Codex reviewed (#264).
3. Required `validate` and `full-validate` pass on that same head, including the negative tests.
4. The owner then merges the PR. An AI session never merges a PR whose escalated review was triggered.

Records call this a **Codex review**, never an independent review: a different AI model reviewing the author's change is still not independence. When another person contributes, the owner reviews that person's PR as a non-author; a human non-author review is welcome whenever one is available, and is recorded as such. A review owed under the earlier human non-author rule is resolved by the Codex review of that PR's final head, recorded as a Codex review.

Codex reviews the consolidated final head after remediation (step 2). Any additional human or specialist review is repeated after a later remediation commit only if that remediation changes the boundary that triggered the review or introduces another review-triggering boundary change. Required CI, exact-head validation, acceptance-to-evidence audit and truthful evidence remain mandatory regardless of review escalation.

## AgentPackage-specific review checklist

Any PR that changes package/runtime/distribution behavior must answer:

1. What exact package/runtime revisions are involved?
2. What permissions, owner-data scopes and external destinations changed?
3. What Memory read/write behavior changed?
4. What Event/background subscriptions changed?
5. What secret/credential boundary changed?
6. What supply-chain/signature/provenance evidence exists?
7. What update/rollback/uninstall behavior changed?
8. What current negative tests prove undeclared/excess authority is denied?
9. What evidence class supports the capability claim?
10. Does the change preserve kernel authority and portability?
11. What Existing Solutions Review supports the Adopt / Adapt / Build decision for any commodity infrastructure introduced or replaced?

## Change policy

A material change to these constitutional principles requires:

- a dedicated issue stating why an existing principle is insufficient or wrong;
- impact analysis across architecture, security, existing contracts and historical evidence;
- escalated review when the change meets the Escalated review criteria above;
- repository-required CI;
- explicit owner approval before merge when the change expands durable authority or weakens an existing safety invariant.

## Cross-role specification review rule (2026-10-10)

For changes to ontology, professional behavior, decision-making or Presence, reviewers MUST consult [Professional Roles and Communication Contract](professional-roles-and-communication-contract.en.md). Require explicit separation of domain facts, role lens, mandate and enforced authority; evidence-grounded reporting; mid-work correction semantics; and negative tests for stale plans, unauthorized effects and false follow-up promises. This is a specification/review refinement under existing C1–C17, **not** a new authorization source or an activation of a paused goal.
