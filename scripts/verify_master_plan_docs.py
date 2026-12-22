#!/usr/bin/env python3
"""Verify canonical internal documents and their historical Korean references."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
TRANSLATION_REFERENCES = (
    ("master-plan-01-personal-assistant-core.ko.md", "master-plan-01-personal-assistant-core.en.md"),
    ("master-plan-02-proposal.ko.md", "master-plan-02-proposal.en.md"),
    ("d-mp2-01-conversation-settings-contract.ko.md", "d-mp2-01-conversation-settings-contract.en.md"),
    ("d-mp2-02-capability-discovery-contract.ko.md", "d-mp2-02-capability-discovery-contract.en.md"),
    ("d-mp2-03-personal-knowledge-retrieval-contract.ko.md", "d-mp2-03-personal-knowledge-retrieval-contract.en.md"),
    ("mp1-d01-personal-space-contract.ko.md", "mp1-d01-personal-space-contract.en.md"),
    ("mp1-d02-capability-lifecycle.ko.md", "mp1-d02-capability-lifecycle.en.md"),
    ("mp1-d03-drive-contract.ko.md", "mp1-d03-drive-contract.en.md"),
    ("development-governance.ko.md", "development-governance.en.md"),
    ("goal-execution-contract.ko.md", "goal-execution-contract.en.md"),
    ("top-level-specification-completion.ko.md", "top-level-specification-completion.en.md"),
    ("mp1-d04-a2a-delegation-contract.ko.md", "mp1-d04-a2a-delegation-contract.en.md"),
    ("mp1-d05-calendar-contract.ko.md", "mp1-d05-calendar-contract.en.md"),
    ("mp1-d06-react-release-contract.ko.md", "mp1-d06-react-release-contract.en.md"),
    ("mp1-remediation.ko.md", "mp1-remediation.en.md"),
    ("subscription-telegram-stabilization-contract.ko.md", "subscription-telegram-stabilization-contract.en.md"),
    ("operating-deployment-preparation-contract.ko.md", "operating-deployment-preparation-contract.en.md"),
    ("op-02-operating-readiness-remediation-contract.ko.md", "op-02-operating-readiness-remediation-contract.en.md"),
    ("scn-d01-first-live-use-scenarios-contract.ko.md", "scn-d01-first-live-use-scenarios-contract.en.md"),
    ("drive-telegram-web-oauth-contract.ko.md", "drive-telegram-web-oauth-contract.en.md"),
    ("file-workspace-first-experience-contract.ko.md", "file-workspace-first-experience-contract.en.md"),
    ("core-primitives-agentpackage-v0.1.ko.md", "core-primitives-agentpackage-v0.1.en.md"),
    ("web-management-contract.ko.md", "web-management-contract.en.md"),
)
KOREAN_REFERENCE_EXCLUSIONS = {
    "first-milestone-report.ko.md", "ux-06-telegram-conversation.ko.md",
    "ux-v1.1-personal-agent-dm.ko.md",
    "product-status.ko.md",
}
REUSE_POLICY_REQUIREMENTS = {
    # #1799: AGENTS.md routes to C15 instead of restating it; the Constitution holds the text.
    ROOT / "AGENTS.md": (
        "Existing Solutions Review",
        "docs/development-constitution.en.md#c15-reuse-first-adopt--adapt--build",
        "Adding a case to existing machinery is Build",
    ),
    DOCS / "development-constitution.en.md": (
        "internal repository candidates and search evidence",
        "standard/platform candidates",
        "`N/A` is not a substitute for the search",
    ),
    ROOT / ".github" / "pull_request_template.md": (
        "- internal repository candidates:",
        "- search evidence (paths/symbols/docs checked):",
        "- decision: `Adopt / Adapt / Build / N/A`",
        "- N/A reason:",
    ),
}
REUSE_COMPATIBILITY_ENTRYPOINTS = (
    ROOT / "GEMINI.md",
    ROOT / ".github" / "copilot-instructions.md",
    ROOT / ".cursor" / "rules" / "agentos-governance.mdc",
    ROOT / ".windsurf" / "rules" / "agentos-governance.md",
    ROOT / ".windsurfrules",
)


def links(text):
    return re.findall(r"\[[^]]+\]\(([^)#]+)(?:#[^)]+)?\)", text)


def verify_document_references(documents=DOCS, references=TRANSLATION_REFERENCES):
    for korean, english in references:
        ko_path, en_path = documents / korean, documents / english
        if not en_path.is_file():
            raise SystemExit(f"missing English canonical document: {english}")
        if not ko_path.is_file():
            raise SystemExit(f"missing historical Korean reference: {korean}")
        ko = ko_path.read_text(encoding="utf-8")
        en = en_path.read_text(encoding="utf-8")
        if f"]({english})" not in ko:
            raise SystemExit(f"historical Korean reference lacks English canonical link: {korean}")
        for text, source in ((en, english), (ko, korean)):
            for link in links(text):
                if not (documents / link).is_file():
                    raise SystemExit(f"missing local link in {source}: {link}")


def verify_reference_registry(documents=DOCS, references=TRANSLATION_REFERENCES,
                              exclusions=KOREAN_REFERENCE_EXCLUSIONS):
    paired = {
        korean.name for korean in documents.glob("*.ko.md")
        if korean.with_name(korean.name.replace(".ko.md", ".en.md")).is_file()
    }
    registered = {korean for korean, _ in references}
    expected = paired - set(exclusions)
    if registered != expected:
        raise SystemExit("Korean reference registry does not cover every eligible internal pair")


def verify_reuse_policy_contract():
    for path, required in REUSE_POLICY_REQUIREMENTS.items():
        text = path.read_text(encoding="utf-8")
        missing = [needle for needle in required if needle not in text]
        if missing:
            raise SystemExit(f"reuse governance missing from {path.relative_to(ROOT)}: {missing}")
    for path in REUSE_COMPATIBILITY_ENTRYPOINTS:
        text = path.read_text(encoding="utf-8")
        if "repository" not in text or "Existing Solutions Review" not in text or "Build" not in text:
            raise SystemExit(f"reuse governance compatibility entrypoint drift: {path.relative_to(ROOT)}")


def main():
    verify_reference_registry()
    verify_reuse_policy_contract()
    verify_document_references()
    print("Canonical internal documents and historical Korean references verified")


if __name__ == "__main__":
    main()
