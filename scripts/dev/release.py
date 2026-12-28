#!/usr/bin/env python3
"""File edits the release workflow makes, kept testable outside Actions (#1472).

`.github/workflows/release.yml` owns the order, the owner approval and every
GitHub call (`gh release`, the formula, record and pin PRs). This script
only reads and rewrites repository files, so each step can be checked on a
temporary copy:

* ``check``    print the in-tree version once it is ready to publish;
* ``notes``    print the GitHub release notes from its manifest entry;
* ``newest``   say whether a version is the newest published release on main
               (a release candidate never is);
* ``formula``  write ``Formula/agentos.rb`` for the published tag archive;
* ``record``   move the entry to ``published``, re-pin ``scripts/install.sh``,
               update the release-status prose and set the next placeholder;
               a release candidate moves to ``candidates`` and touches none of those;
* ``register`` record a maintenance-line release on main (#533);
* ``pin``      pin the README installer to the commit that installs it.

A release candidate ``vX.Y.Z-rc.N`` (in-tree ``X.Y.ZrcN``, PEP 440) goes through
the same workflow and approval but is a GitHub pre-release, never "Latest", and
never moves the installer, the formula, the READMEs or the site. It is recorded
under ``candidates``; ``published`` keeps meaning stable releases.

A release comes from ``main`` or from a maintenance line ``maint/X.Y`` (#533).
``main``'s manifest lists every published release; each branch keeps an
in-tree version that is unpublished and newer than everything published on it.

Nothing here measures a checksum or claims an installed observation: the
workflow passes in the served archive digest, and ``observed`` stays pending
until the owner records their own upgrade (docs/release.en.md).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from stamp_site_release import PIN  # noqa: E402  the README pin the site stamp reads
from verify_readme_localization import (  # noqa: E402  the sentences the README check requires
    README_PRE_RELEASE_BOUNDARIES,
    README_RELEASE_BOUNDARIES,
    STATUS_PRE_RELEASE_SENTENCES,
    STATUS_RELEASE_SENTENCES,
)

MANIFEST = "docs/release-manifest.json"
INSTALLER = "scripts/install.sh"
PYPROJECT = "pyproject.toml"
TEMPLATE = ROOT / "deploy" / "homebrew" / "agentos.rb.template"
#: The Homebrew formula lives in this repository, which is its own tap (#45):
#: `brew tap jongtae/still https://github.com/Jongtae/Still`. It is absent until
#: the first release, because before then there is no archive to point at.
FORMULA = "Formula/agentos.rb"
FORMULA_HEADER = ("# Written by scripts/dev/release.py formula from deploy/homebrew/agentos.rb.template\n"
                  "# for the published tag archive. Change the template, not this file.\n\n")
READMES = ("README.md", "docs/i18n/README.ko.md", "docs/i18n/README.ja.md", "docs/i18n/README.zh-CN.md")
QUICKSTART = "docs/QUICKSTART.md"
#: Prose that names the newest published release. Each file must name it, so
#: a reworded sentence fails here instead of silently keeping an old version.
RELEASE_PROSE = READMES + (
    "docs/product-status.en.md",
    "docs/product-status.ko.md",
    QUICKSTART,
)
#: The sentence each file carries before the first Still release, and its
#: released form. The first ``record`` replaces one with the other.
FIRST_RELEASE_PROSE = {
    **{name: (README_PRE_RELEASE_BOUNDARIES[name], README_RELEASE_BOUNDARIES[name]) for name in READMES},
    **{name: (STATUS_PRE_RELEASE_SENTENCES[name], STATUS_RELEASE_SENTENCES[name])
       for name in STATUS_PRE_RELEASE_SENTENCES},
    # #86: the Quickstart's install note under its one-line installer.
    QUICKSTART: ("No Still release is published yet. Until the first one, `v0.1.0`, this command and the Homebrew "
                 "commands below stop without installing anything; run Still from a checkout instead "
                 "([source installation](#remote-host--source-installation)).",
                 "This command and the Homebrew commands below install the newest published release, "
                 "`v{version}` ({date}). To run unreleased `main`, use a checkout instead "
                 "([source installation](#remote-host--source-installation))."),
}
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
#: A release candidate in its two spellings: the in-tree version is PEP 440
#: (`1.0.0rc1`), the tag and the manifest use SemVer (`1.0.0-rc.1`).
PEP440_RC = re.compile(r"^(\d+\.\d+\.\d+)rc(\d+)$")
CANDIDATE = re.compile(r"^(\d+\.\d+\.\d+)-rc\.(\d+)$")
#: A maintenance line: patches of one minor, cut from its newest tag (#533).
LINE = re.compile(r"^maint/(\d+)\.(\d+)$")


class ReleaseError(RuntimeError):
    pass


def version_key(value: str) -> tuple[float, ...]:
    """Sort key of a version in either spelling: a candidate sorts just before its final release."""
    candidate = PEP440_RC.match(value) or CANDIDATE.match(value)
    base, number = (candidate[1], int(candidate[2])) if candidate else (value, float("inf"))
    return (*(int(part) for part in base.split(".")), number)


def is_candidate(version: str) -> bool:
    return bool(CANDIDATE.match(version))


def candidate_tag_version(in_tree: str) -> str:
    """`1.0.0rc1` (PEP 440) -> `1.0.0-rc.1` (the tag and manifest form)."""
    match = PEP440_RC.match(in_tree)
    if not match or int(match[2]) < 1 or match[2] != str(int(match[2])):
        raise ReleaseError(f"{in_tree} is not an X.Y.ZrcN release candidate version")
    return f"{match[1]}-rc.{match[2]}"


def candidate_in_tree_version(version: str) -> str:
    """`1.0.0-rc.1` (tag form) -> `1.0.0rc1` (PEP 440)."""
    match = CANDIDATE.match(version)
    if not match:
        raise ReleaseError(f"{version} is not an X.Y.Z-rc.N candidate version")
    return f"{match[1]}rc{match[2]}"


def _next_candidate(version: str) -> str:
    match = CANDIDATE.match(version)
    return f"{match[1]}-rc.{int(match[2]) + 1}"


def project_version(root: Path) -> str:
    with open(root / PYPROJECT, "rb") as handle:
        return tomllib.load(handle)["project"]["version"]


def load_manifest(root: Path) -> dict:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))


def save_manifest(root: Path, data: dict) -> None:
    (root / MANIFEST).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def newest_published(data: dict) -> dict | None:
    """The newest published release, or None before the first Still release."""
    if not data["published"]:
        return None
    return max(data["published"], key=lambda row: version_key(row["version"]))


def unpublished_entry(data: dict, version: str) -> dict:
    for row in data["unpublished"]:
        if row["version"] == version:
            return row
    raise ReleaseError(f"{MANIFEST} has no unpublished entry for {version}")


def check(root: Path, branch: str = "main") -> str:
    """Return the version (tag form) if the preparation PR made it publishable on ``branch``."""
    in_tree = project_version(root)
    candidate = bool(PEP440_RC.match(in_tree))
    if not candidate and not SEMVER.match(in_tree):
        raise ReleaseError(f"{in_tree} is neither a stable X.Y.Z version nor an X.Y.ZrcN release candidate")
    version = candidate_tag_version(in_tree) if candidate else in_tree
    line = LINE.match(branch)
    if branch != "main" and not line:
        raise ReleaseError(f"{branch} is neither main nor a maintenance line maint/X.Y")
    if candidate and branch != "main":
        raise ReleaseError(f"{version} is a release candidate; candidates are prepared on main only")
    if line and version_key(version)[:2] != (int(line[1]), int(line[2])):
        raise ReleaseError(f"{version} is not a patch of the {branch} line")
    data = load_manifest(root)
    newest = newest_published(data)
    # A candidate's base version is a release still to come, so it must be newer
    # than every stable release; `1.0.0rc1` sorts before `1.0.0` (PEP 440).
    base = version.split("-")[0]
    if newest and version_key(base) <= version_key(newest["version"]):
        raise ReleaseError(f"{version} is not newer than the published v{newest['version']}")
    if candidate and version in {row["version"] for row in data.get("candidates", [])}:
        raise ReleaseError(f"{MANIFEST} already records the candidate {version}")
    entry = unpublished_entry(data, version)
    # The post-release placeholder carries no boundary; a prepared release
    # must say what it does not claim before it can be published.
    for field in ("carries", "not_claimed"):
        if not str(entry.get(field) or "").strip():
            raise ReleaseError(f"the {version} entry needs a non-empty '{field}'")
    return version


def notes(root: Path, version: str, milestone_url: str) -> str:
    entry = unpublished_entry(load_manifest(root), version)
    lines = [entry["carries"].strip(), "", "## Verification at release", "", entry["not_claimed"]]
    if is_candidate(version):
        lines += ["", *_candidate_instructions(version)]
    if milestone_url:
        lines += ["", f"[Release milestone]({milestone_url})"]
    return "\n".join(lines) + "\n"


def _candidate_instructions(version: str) -> list[str]:
    url = f"https://github.com/Jongtae/Still/archive/refs/tags/v{version}.tar.gz"
    return [
        "## Try this release candidate",
        "",
        f"v{version} is a pre-release. The one-line installer, the Homebrew formula and the README still",
        "install the newest stable release; nothing installs this candidate unless you ask for it.",
        "",
        "Back up your data first; moving owner data back to an older build is not promised.",
        "Compare the archive's SHA-256 with the `candidates` entry of `docs/release-manifest.json`, then install it:",
        "",
        "```sh",
        "# macOS, and Alpine Linux",
        f'uv tool install --force --python 3.13 "personal-agentos[mcp-host] @ {url}"',
        "# other Linux and WSL2",
        f'uv tool install --force --python 3.13 "personal-agentos[mcp-host,linux-browser] @ {url}"',
        "```",
        "",
        "To go back, run the one-line installer from the README again; it reinstalls the newest stable release.",
    ]


def newest(root: Path, version: str) -> bool:
    """Whether ``version`` is (or is about to be) the newest published release in ``root``.

    Run on main's tree: only the newest release moves the formula, the installer
    pin, the README pin, the site and GitHub's "Latest" badge (#533). A re-run
    after main recorded it still answers true. A release candidate is never the
    newest: it moves none of them.
    """
    if is_candidate(version):
        return False
    current = newest_published(load_manifest(root))
    return current is None or version_key(version) >= version_key(current["version"])


def _replace_once(text: str, pattern: str, value: str, what: str) -> str:
    new, count = re.subn(pattern, value, text, count=1, flags=re.M)
    if count != 1:
        raise ReleaseError(f"could not find {what}")
    return new


def _formula_body(text: str) -> str:
    start = text.find("class Agentos < Formula")
    if start < 0:
        raise ReleaseError("no `class Agentos < Formula` in the formula")
    return text[start:].strip()


def render_formula(version: str, sha256: str, template: Path = TEMPLATE) -> str:
    body = _formula_body(template.read_text(encoding="utf-8"))
    return FORMULA_HEADER + body.replace("__VERSION__", version).replace("__SHA256__", sha256) + "\n"


def formula(root: Path, version: str, sha256: str, template: Path = TEMPLATE) -> None:
    """Write the formula for a published archive; refuse one that drifted from the template.

    `brew test` runs the formula's own test block, so a weakened install body
    and test would still pass on their own; the reviewed template is the
    reference for every line except url and sha256 (docs/release.en.md step 7).
    """
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ReleaseError("sha256 must be 64 lowercase hex characters")
    rendered = render_formula(version, sha256, template)
    path = root / FORMULA
    if path.exists():
        text = path.read_text(encoding="utf-8")
        text = _replace_once(text, r'^(\s*url ")[^"]+/archive/refs/tags/v[^"]+\.tar\.gz"',
                             rf'\g<1>https://github.com/Jongtae/Still/archive/refs/tags/v{version}.tar.gz"',
                             "the formula url")
        text = _replace_once(text, r'^(\s*sha256 ")[0-9a-f]{64}"', rf'\g<1>{sha256}"', "the formula sha256")
        if _formula_body(text) != _formula_body(rendered):
            raise ReleaseError(f"{FORMULA} differs from {template.name} beyond url and sha256; "
                               "re-sync them by hand (docs/release.en.md step 7)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")


def _set_installer_pin(text: str, name: str, value: str) -> str:
    return _replace_once(text, rf'^{name}="[^"]*"$', f'{name}="{value}"', f"{name} in {INSTALLER}")


def _check_measurements(commit: str, sha256: str, tag_date: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ReleaseError("commit must be a full 40-character SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ReleaseError("sha256 must be 64 lowercase hex characters")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag_date):
        raise ReleaseError("tag date must be YYYY-MM-DD")


def _published_row(entry: dict, version: str, commit: str, sha256: str, tag_date: str, formula_pr: str) -> dict:
    formula_note = (f"Homebrew formula PR {formula_pr} merged after its macOS formula install and brew test passed."
                    if formula_pr else
                    "The Homebrew formula and installer were left on the newer release they already install.")
    return {
        "version": version,
        "tag": f"v{version}",
        "commit": commit,
        "archive_sha256": sha256,
        "state": "published",
        "carries": entry["carries"],
        "tag_date": tag_date,
        "observed": (f"Published by the release workflow after owner approval. The served tag archive "
                     f"SHA-256 was measured twice and matched; {formula_note} The owner's own installed upgrade is "
                     "not yet recorded."),
        "not_claimed": entry["not_claimed"],
    }


def _candidate_row(entry: dict, version: str, commit: str, sha256: str, tag_date: str) -> dict:
    return {
        "version": version,
        "tag": f"v{version}",
        "commit": commit,
        "archive_sha256": sha256,
        "state": "candidate",
        "carries": entry["carries"],
        "tag_date": tag_date,
        "observed": ("Published as a GitHub pre-release by the release workflow after owner approval. The served "
                     "tag archive SHA-256 was measured twice and matched. It is not a stable release: the "
                     "installer, the Homebrew formula, the READMEs and the site were not moved."),
        "not_claimed": entry["not_claimed"],
    }


def _placeholder(version: str, after: str) -> dict:
    return {
        "version": version,
        "tag": None,
        "commit": None,
        "why_no_commit": "The future tagged release commit does not exist; no earlier source SHA can stand in for it.",
        "archive_sha256": None,
        "state": "unpublished",
        "why_no_checksum": f"No v{version} GitHub tag archive exists; its served SHA-256 must be measured only after publication.",
        "carries": (f"Next development-source version after v{after}. This placeholder does not choose the "
                    "next release's version or claim a new product capability; the release-preparation PR does."),
    }


def _next_patch(version: str) -> str:
    major, minor, patch = version_key(version)[:3]
    return f"{major}.{minor}.{patch + 1}"


def _set_project_version(root: Path, version: str) -> None:
    pyproject = root / PYPROJECT
    pyproject.write_text(_replace_once(pyproject.read_text(encoding="utf-8"), r'^version = "[^"]+"$',
                                       f'version = "{version}"', f"the version in {PYPROJECT}"),
                         encoding="utf-8")


def _move_to_release(root: Path, previous: dict | None, version: str, sha256: str, tag_date: str) -> None:
    """Point the installer and the release-status prose at ``version``, all or nothing."""
    installer = root / INSTALLER
    pinned = _set_installer_pin(installer.read_text(encoding="utf-8"), "AGENTOS_VERSION", version)
    pinned = _set_installer_pin(pinned, "AGENTOS_ARCHIVE_SHA256", sha256)
    if previous is None:
        _record_first_release_prose(root, version, tag_date)
        installer.write_text(pinned, encoding="utf-8")
        return
    # Only the release-status sentence moves; a line about an earlier
    # release's behavior keeps naming that release (#313).
    texts = {}
    for name in RELEASE_PROSE:
        sentence = FIRST_RELEASE_PROSE[name][1]
        before = sentence.format(version=previous["version"], date=previous.get("tag_date"))
        text = (root / name).read_text(encoding="utf-8")
        if text.count(before) != 1:
            raise ReleaseError(f"{name} no longer names v{previous['version']} in its release-status sentence; "
                               "update it by hand")
        texts[name] = text.replace(before, sentence.format(version=version, date=tag_date))
    for name, text in texts.items():
        (root / name).write_text(text, encoding="utf-8")
    installer.write_text(pinned, encoding="utf-8")


def record(root: Path, version: str, commit: str, sha256: str, tag_date: str, formula_pr: str) -> str:
    """Record a published release on the branch it came from and return the next placeholder version.

    The branch's formula moves with it. On main the formula PR already did
    that, so nothing changes; a maintenance line's formula is not the tap's,
    but it must name the line's newest release like main's does (#533).
    """
    _check_measurements(commit, sha256, tag_date)
    data = load_manifest(root)
    entry = unpublished_entry(data, version)
    if is_candidate(version):
        # Recorded beside the stable releases, never among them; no formula,
        # installer pin or release-status sentence is touched.
        following = _next_candidate(version)
        data.setdefault("candidates", []).append(_candidate_row(entry, version, commit, sha256, tag_date))
        data["unpublished"].remove(entry)
        data["unpublished"].append(_placeholder(following, version))
        save_manifest(root, data)
        _set_project_version(root, candidate_in_tree_version(following))
        return following
    previous = newest_published(data)
    following = _next_patch(version)
    if (root / FORMULA).exists():
        formula(root, version, sha256)
    _move_to_release(root, previous, version, sha256, tag_date)
    data["unpublished"].remove(entry)
    data["published"].append(_published_row(entry, version, commit, sha256, tag_date, formula_pr))
    data["unpublished"].append(_placeholder(following, version))
    save_manifest(root, data)
    _set_project_version(root, following)
    return following


def register(root: Path, source: Path, version: str, commit: str, sha256: str, tag_date: str,
             formula_pr: str) -> str:
    """Record on main a release published from a maintenance line (#533).

    ``source`` is the approved release commit's tree, which holds the prepared
    entry. Main's manifest gains the published row. Main's in-tree version moves
    past ``version`` only when it does not already exceed it. The installer and
    release-status prose move only when ``version`` is the newest published
    release: a patch of an older minor never moves them backwards. Returns
    main's in-tree version afterwards.
    """
    _check_measurements(commit, sha256, tag_date)
    if is_candidate(version):
        raise ReleaseError(f"{version} is a release candidate; candidates are not released from a maintenance line")
    entry = unpublished_entry(load_manifest(source), version)
    data = load_manifest(root)
    if version in {row["version"] for row in data["published"]}:
        raise ReleaseError(f"{MANIFEST} on main already records {version}")
    previous = newest_published(data)
    if previous is None or version_key(version) > version_key(previous["version"]):
        _move_to_release(root, previous, version, sha256, tag_date)
    data["published"].append(_published_row(entry, version, commit, sha256, tag_date, formula_pr))
    data["published"].sort(key=lambda row: version_key(row["version"]))
    data["unpublished"] = [row for row in data["unpublished"] if row["version"] != version]
    in_tree = project_version(root)
    if version_key(in_tree) <= version_key(version):
        in_tree = _next_patch(version)
        data["unpublished"] = [row for row in data["unpublished"]
                               if version_key(row["version"]) > version_key(version)]
        data["unpublished"].append(_placeholder(in_tree, version))
        _set_project_version(root, in_tree)
    save_manifest(root, data)
    return in_tree


def _record_first_release_prose(root: Path, version: str, tag_date: str) -> None:
    """Replace each "no release yet" sentence with its released form, all or nothing."""
    texts = {}
    for name in RELEASE_PROSE:
        before, after = FIRST_RELEASE_PROSE[name]
        text = (root / name).read_text(encoding="utf-8")
        if text.count(before) != 1:
            raise ReleaseError(f"{name} no longer carries its pre-release status sentence; "
                               "update its release-status sentence by hand")
        texts[name] = text.replace(before, after.format(version=version, date=tag_date))
    for name, text in texts.items():
        (root / name).write_text(text, encoding="utf-8")


def pin(root: Path, commit: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ReleaseError("commit must be a full 40-character SHA")
    for name in READMES:
        path = root / name
        text = path.read_text(encoding="utf-8")
        new, count = PIN.subn(lambda m: m.group(1) + commit + m.group(3), text)
        if not count:
            raise ReleaseError(f"{name} has no pinned installer URL")
        path.write_text(new, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check")
    p.add_argument("--branch", default="main")
    p = sub.add_parser("notes")
    p.add_argument("--version", required=True)
    p.add_argument("--milestone-url", default="")
    p = sub.add_parser("newest")
    p.add_argument("--version", required=True)
    p = sub.add_parser("formula")
    p.add_argument("--version", required=True)
    p.add_argument("--sha256", required=True)
    p = sub.add_parser("record")
    p.add_argument("--version", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--formula-pr", required=True)
    p = sub.add_parser("register")
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--formula-pr", default="")
    p = sub.add_parser("pin")
    p.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            print(check(args.root, args.branch))
        elif args.command == "notes":
            sys.stdout.write(notes(args.root, args.version, args.milestone_url))
        elif args.command == "newest":
            print("true" if newest(args.root, args.version) else "false")
        elif args.command == "formula":
            formula(args.root, args.version, args.sha256)
        elif args.command == "record":
            print(record(args.root, args.version, args.commit, args.sha256, args.date, args.formula_pr))
        elif args.command == "register":
            print(register(args.root, args.source, args.version, args.commit, args.sha256, args.date,
                           args.formula_pr))
        else:
            pin(args.root, args.commit)
    except ReleaseError as exc:
        print(f"release: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
