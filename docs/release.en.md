# Release procedure

Canonical English source. This writes down a procedure that previously existed
only as repository-only code in `scripts/dev/delivery.py`, where
`_run_release` returns unconditionally at its first statement, so the body
below it never executes. That guard stays; this document is not a request to
re-enable it, and `tests/test_delivery.py` continues to assert the helper fails
closed with `blocked-manual-governance-execution-required`.

## What the published artifact actually is

A Still release is a **GitHub tag source archive** of `Jongtae/Still`, not a
wheel. Both install paths consume that archive:

- `scripts/install.sh` pins its version and SHA-256;
- the Homebrew formula `Formula/agentos.rb` in this repository points at it:

```ruby
url "https://github.com/Jongtae/Still/archive/refs/tags/vX.Y.Z.tar.gz"
sha256 "<64 hex>"
```

There is no separate tap project (#45). This repository is its own tap:
`brew tap jongtae/still https://github.com/Jongtae/Still`, then
`brew install jongtae/still/agentos`. The formula keeps the `agentos` name,
command and data directory for compatibility with existing installs.
`deploy/homebrew/agentos.rb.template` is its render source: the release
workflow writes `Formula/agentos.rb` from it and refuses a formula whose body
drifted from it.

The predecessor's releases (`v1.0.4`–`v1.4.1`, from the private
`Jongtae/agentos` and its `Jongtae/homebrew-agentos` tap) are not Still
releases. Their manifest is preserved unchanged in
`docs/history/predecessor-release-manifest.json`.

## Before the first release

Still restarted its version at `0.1.0`, and `v0.1.0` is its first release.
Until it is published, `docs/release-manifest.json` has no `published` entry,
`scripts/install.sh` has empty release pins and stops without downloading
anything, `Formula/agentos.rb` does not exist, and the README and product-status
pages carry a "no Still release is published yet" sentence. The README installer
URL follows `main`, because there is no release commit to pin it to.
`scripts/stamp_site_release.py` refuses to stamp the site in this state, so
`deploy-pages` cannot publish a site that names a version. The first `record`
replaces each "no release yet" sentence with its released form, and the
following `pin` pins the README installer to a commit.

## Ordering, and why the checksum cannot be precomputed

The archive the `sha256` describes **does not exist until the tag is pushed**.
GitHub generates it on demand, and its gzip output is not guaranteed to be
byte-identical to a local `git archive`. So the checksum is irreducibly
post-publication. Any formula committed before that point must carry the
`__SHA256__` placeholder; a fabricated hex string would produce a formula that
looks reviewable and installs nothing.

## Release notes template

Write the public notes in English. Put the Markdown below in the release's
`carries` value in `docs/release-manifest.json`, using JSON newline escapes.
Omit a feature or improvement section when it has no entries. Keep upgrade
notes visible and state when no manual upgrade steps are needed.

Start each entry with a short, bold noun phrase that names the capability,
fix, or compatibility change. Follow it with one or two sentences about the
previous limitation or unmet need, what changed, and what the owner can now
do or expect. Use the linked issue to establish the prior behavior. If the
issue establishes a need but no previous defect, describe that need. Finish
with direct links to the relevant issues.

Use upgrade notes for removals, changed defaults, migrations, and actions
owners need to take. Record verification gaps separately in `not_claimed`.
The workflow appends that evidence and the milestone link to the public notes.

```markdown
<One sentence on the main user-facing change in this release.>

## New features

- **<Capability name>.** <Owner need and what the new capability enables.> [#123](https://github.com/Jongtae/Still/issues/123)

## Improvements and fixes

- **<Area or behavior name>.** <Previous limitation. What now happens.> [#124](https://github.com/Jongtae/Still/issues/124)

## Upgrade notes

- **<Compatibility or migration name>.** <Who is affected and what they need to do or expect.> [#125](https://github.com/Jongtae/Still/issues/125)
```

For example, an improvement could read as follows.

- **Consistent Work status.** Closing messages and Continue offers could disagree.
  Both now use the recorded goal outcome and effect state.
  [#632](https://github.com/Jongtae/Still/issues/632)

## Steps

Steps 1–4 are reversible and form one release-preparation PR. Steps 5 onward
publish. Since #1472 `.github/workflows/release.yml` performs steps 5–7 and 9–12
after the owner approves its `release` environment; step 8 stays with the
owner, and step 13 with the preparing session and the owner. The numbered steps below are what the workflow does and the manual
fallback when it cannot.

1. **Decide the version.** Close or move the open issues of the `vX.Y.Z`
   milestone, choose the bump with the
   [version policy](governance/release-policy.en.md#versioning), and set
   `version` in `pyproject.toml` (and `uv lock`). It must differ from the
   newest tag; `tests/test_release_traceability.py` fails if they converge,
   because an in-tree version equal to the last release makes source
   indistinguishable from the shipped build.
2. **Record what the release carries.** Replace the placeholder `unpublished`
   entry in `docs/release-manifest.json` with the release's own: `carries`
   (the English Markdown from the [release notes template](#release-notes-template))
   and `not_claimed` (what was not observed, such as a live external effect).
   The workflow refuses an entry without both.
3. **Run the full suite and the verifier gates** on the exact commit:
   `pytest tests`, `python3 -m unittest discover -s tests -t tests`,
   `scripts/verify_master_plan_docs.py`, and `scripts/verify_src_layout.py`.
   **Then re-run the affected owner flows on real models** (#1212, owner
   decision 2026-11-25; the budgeted exception in [Development Governance,
   *Verification depth*](development-governance.en.md#verification-depth)). The preparing session does this on the owner's Mac;
   the owner does not. List the scenarios the changes since the last tag
   select (`cd evals && PYTHONPATH=.:../src python -m agentos_eval.selection
   --diff vPREVIOUS..HEAD`) and run only those, once each, on both routes, for
   example the browser shop world:
   `python3 -m agentos_eval sweep --world shop --worker both --claude-auth subscription --epochs 1 --instances 1 --seed <fresh snapshot> --scenarios <selected ids>`
   (see [the eval README](../evals/README.md), *Browser world*). Take a fresh
   seed first (`agentos_eval snapshot`), so the run uses the owner's current
   settings. When nothing is selected, record that and skip it. A failing
   scenario is a blocker in the Release Decision Brief until it is fixed or
   recorded as a known limitation; an `infra:` error is reported as such, not
   as a product failure. The evidence class is `sandbox-world` (a real AI
   against a local simulated site), never a live-store claim. The model-free
   half of the same flows already runs in every `validate`
   (`tests/test_eval_world_shop.py`).
4. **Merge to `main`** through the normal issue/PR/CI path from a
   `release/<issue>-vX.Y.Z` branch, with the Release Decision Brief in the PR.
   That merge starts the release workflow, which checks the branch name, the
   manifest entry, that the tag does not exist (or already names this exact
   commit, when a run is re-run after a partial failure) and that the
   milestone has no open issue, then waits for the owner.

--- everything below publishes ---

The owner approves the `release` environment deployment in the Actions run.
The `release` environment admits `main` and maintenance lines `maint/*` only
(see *Maintenance releases*), requires the owner as reviewer
and holds `RELEASE_TOKEN`, a fine-grained token limited to contents and pull
requests on this repository; the workflow stops
before any change if that secret is missing, and before the tag until
`validate` has passed on the release commit itself. Code that runs with the
credential comes from the approved release commit, never from a newer `main`.
Every workflow step is safe to re-run after a partial failure, with *Re-run
failed jobs* or *Re-run all jobs*: an existing tag is accepted only when it
names the release commit, an existing GitHub release is kept, and an existing
PR is accepted only when it is merged or still open (#313).

5. **Tag and push** `vX.Y.Z` at the merge commit, and create the GitHub release.
   The workflow uses `gh release create --target <merge commit>` with notes
   from the manifest entry (`scripts/dev/release.py notes`) followed by
   GitHub's generated notes.
6. **Compute the archive checksum** of
   `https://github.com/Jongtae/Still/archive/refs/tags/vX.Y.Z.tar.gz`.
   The workflow downloads it twice and fails if the two digests differ.
7. **Write the formula.** Only after the archive exists, render
   `Formula/agentos.rb` from `deploy/homebrew/agentos.rb.template` with the
   tag and `sha256` (`scripts/dev/release.py formula`). An existing formula
   must match the template in every line except `url` and `sha256`, or the
   workflow refuses it. In particular, `pip install` must include the
   `[mcp-host]` extra and the formula test must import `mcp.server.stdio`;
   a plain `pip install buildpath` leaves the CLI bridge dependency absent.
   The workflow opens the formula PR in this repository, waits for its checks,
   including the `install-smoke` macOS `brew install`/`brew test` of that exact
   formula, and merges only when they pass.

   Change the formula only in the template, never in `Formula/agentos.rb`.
8. **Verify the install**: `brew update`, `brew upgrade jongtae/still/agentos`,
   `brew test jongtae/still/agentos` (which also checks the bridge import), then
   `python3 scripts/quickstart_install_check.py`. This is the owner's step;
   the workflow records `observed` as "not yet recorded" until a follow-up
   change adds what the owner saw.

9. **Record the published release.** Add the computed `sha256`, the tag and
   the version to the `published` list in `docs/release-manifest.json`, and
   remove the matching `unpublished` entry. In the same change, set
   `AGENTOS_VERSION` and `AGENTOS_ARCHIVE_SHA256` in `scripts/install.sh` to
   that release; `tests/test_install_script.py` fails until they match, and
   the `install-smoke` workflow then runs the real installer on Linux and macOS.
   The workflow also moves the release-status sentences in the four READMEs,
   `docs/QUICKSTART.md` and `docs/product-status.*.md` to the new version
   (`scripts/dev/release.py record`), and refuses to guess when one was
   reworded. Other lines that name an earlier release, such as notes on its
   past behavior, are left alone.
10. **Bump `pyproject.toml` to the next version immediately.** Steps 9 and 10
    must land together. `test_the_in_tree_version_is_not_a_published_version`
    fails the moment a version appears in `published` while `pyproject.toml`
    still names it, so recording the release without bumping turns `main` red
    — which is the intended signal that source and shipped build have become
    indistinguishable, not a test defect. The workflow opens steps 9–10 as one
    PR and merges it once its checks pass, then opens a second PR, merged the
    same way, that pins the README one-line installer to that merged commit
    (`scripts/dev/release.py pin`), because a commit cannot name itself. Like
    the formula PR, neither relies on GitHub auto-merge, which needs branch
    protection on `main`, and a failing check stops the workflow before merge.

11. **Deploy the site.** After the pin PR merges, the workflow dispatches
    `deploy-pages` on `main` with its own job token (not `RELEASE_TOKEN`).
    That run stamps the new pin and version into `site/` and publishes it.
    The owner's approval of the `release` deployment is the site's promotion
    decision too (#313); `deploy-pages` itself still has no push trigger, so
    nothing else deploys the site. Run it by hand only when a release was
    finished outside the workflow.

12. **Close the milestone.** The `vX.Y.Z` milestone is the release's scope;
    it closes once every step above has succeeded. A separate
    `close-milestone` job that needs `publish` does it with its own job token
    and `issues: write`, which neither `RELEASE_TOKEN` nor the `release`
    environment holds (#335). If an earlier step fails, the milestone stays
    open. A re-run accepts an already closed milestone, and the job refuses to
    close one that gained an open issue during the release: move that issue
    to the next milestone and re-run the job. By hand:
    `gh api -X PATCH repos/Jongtae/Still/milestones/<number> -f state=closed`.
    The same job then closes the release issue named by the
    `release/<issue>-vX.Y.Z` branch, with a comment naming the tag and release
    (#844). The preparation PR only refers to that issue, because it merges
    before publication; an issue already closed is left alone on a re-run.
    By hand: `gh issue close <issue> --reason completed`.

13. **Close out.** After the workflow finishes, before the release is reported
    done (#844):
    - `validate` has passed on the last commit the release put on `main`, the installer
      pin. The workflow ends before that run does (#2271).
    - The session that prepared the release did so in its own worktree, never
      in the owner's main checkout. It removes its local `release/<issue>-vX.Y.Z`
      branch and that worktree. The remote branches of the preparation, formula,
      record and pin PRs are deleted at merge.
    - The owner's own running Still moves to the release. An owner who runs
      Still from the source checkout updates that checkout to `main` and
      restarts Still; one who installed it with Homebrew does step 8. Until
      then the running instance still runs the code it started with.

    Step 8 has not been recorded as observed since v0.1.0, and the owner runs
    Still from the source checkout, which step 8 does not cover.

## Maintenance releases

A patch can ship from a maintenance line while `main` carries the next
minor (#533; [release policy](governance/release-policy.en.md#scope-and-branches)).

1. **Cut the line** from the minor's newest tag: `git push origin vX.Y.Z:refs/heads/maint/X.Y`.
   The line runs its own `release.yml` and `scripts/dev/release.py`, so a
   line cut from a tag older than this procedure first receives the release
   tooling of `main` as a cherry-pick PR. Later release-tooling fixes are
   cherry-picked to every line that will still release.
2. **Bring the fixes**: each fix merges to `main` first, then a cherry-pick PR
   (`git cherry-pick -x`) targets `maint/X.Y`, in the `vX.Y.Z` milestone.
3. **Prepare** exactly as steps 1–4 above, with the release-preparation PR
   targeting `maint/X.Y`. `release.py check --branch maint/X.Y` refuses any
   version that is not an `X.Y.*` patch.
4. **Publish**: merging it starts the workflow on `maint/X.Y`; the owner
   approves the same `release` environment. The tag names the line's
   release commit. The record PR (step 9–10) targets the line and also
   points the line's own `Formula/agentos.rb` at the patch, so the line stays
   consistent (the tap reads `main`'s formula only), and a
   *register* PR adds the published row to `main`'s manifest, which lists
   every published release, and moves `main`'s in-tree version past the patch
   only if it does not already exceed it.
5. **Only the newest release moves what owners install.** When the patch is
   newer than every release on `main`'s manifest, the formula, the installer
   pin, the release-status prose, the README pin, the site and GitHub's
   "Latest" badge move to it as for a `main` release. A patch of an older
   minor published after a newer minor moves none of them
   (`gh release create --latest=false`); it is recorded only.

The repository settings this needs are the owner's: the `release` environment's
deployment-branch policy admits `maint/*` next to `main`, and the ruleset that
protects `main` (no deletion or force-push, pull request and `validate`
required) also targets `refs/heads/maint/*`. `validate` and `install-smoke` run
on pull requests to and pushes on `maint/*`, and every pushed commit keeps its
own `validate` run (#292).

## Release candidates

A release candidate `vX.Y.Z-rc.N` (#2283) goes through the same workflow, the
same checks and the same owner approval as a release, and never becomes what a
normal install gives. Prepare it from `main` only, like steps 1–4, with these
differences:

- The in-tree version in `pyproject.toml` is PEP 440, `X.Y.ZrcN`; the tag, the
  manifest entry, the milestone and the branch use the SemVer form:
  `vX.Y.Z-rc.N`, a `vX.Y.Z-rc.N` milestone and `release/<issue>-vX.Y.Z-rc.N`.
  `scripts/dev/release.py check` maps one to the other and refuses a malformed
  version, a base `X.Y.Z` that is not newer than the newest stable release, a
  candidate already recorded, and a maintenance line.
- The `unpublished` manifest entry named `X.Y.Z-rc.N` carries `carries` and
  `not_claimed` as for a release. The release notes gain a generated
  *Try this release candidate* section: how to install it and how to go back.
- After approval the workflow tags the commit, creates a GitHub **pre-release**
  that is not marked latest (`--prerelease --latest=false`), and measures the
  archive twice. It does **not** write the Homebrew formula, move
  `scripts/install.sh`, the README pins or the release-status sentences, or
  deploy the site: `release.py newest` is false for a candidate.
- The record PR moves the entry to the `candidates` list of
  `docs/release-manifest.json` with its commit and archive SHA-256, and sets the
  in-tree version to the next candidate placeholder (`X.Y.Z-rc.N+1`,
  `X.Y.Zrc{N+1}`). `published` keeps meaning stable releases, so the installer
  pin test, `tests/test_upgrade_safety_net_2137.py` and the step-back check
  keep meaning the latest stable release.
- Opt in: the notes give a `uv tool install --force` command for the tag
  archive, to be compared with the SHA-256 in `candidates`. Go back: run the
  one-line installer of the README again; it installs the newest stable
  release. Moving owner data back to an older build is not promised, so back it
  up first.

The final release is prepared afterwards as usual (`X.Y.Z`); its in-tree
version replaces the candidate placeholder.

## Evidence classes

Steps 1–4 produce **contract/static** evidence. Step 8 is the only step that
produces **installed-smoke** evidence, and a real login service surviving a
machine restart plus a Telegram result with no terminal open remain
**owner live** — `scripts/quickstart_install_check.py` returns
`"background_service": "owner_validation_pending"` by construction and does not
install or mutate a launchd service.

Do not describe a release as verified on the strength of steps 1–4.

## Release decision policy

Before following the publication steps above, consult [Release Governance and Version Policy](governance/release-policy.en.md). Merging ordinary code does not trigger a release; merging a release-preparation PR starts a workflow that publishes nothing until the owner approves it. AI may prepare the release brief but may not authorize publication or approve the `release` environment. The fail-closed `scripts/dev/delivery.py` helper stays disabled; archive-checksum ordering, Homebrew formula update, install smoke and manifest evidence rules are unchanged.
