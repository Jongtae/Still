from __future__ import annotations

from importlib.metadata import requires, version
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

import pytest
import yaml
from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]
UV_VERSION = "0.11.33"
SETUP_UV_REF = "36300bab3f61b84e19f32b6bd26b7897f3c7e951"
MCP_VERSION = "2.3.0"


def _toml(path: str) -> dict:
    return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))


def test_uv_lock_covers_the_claimed_profiles_and_real_boundary() -> None:
    project = _toml("pyproject.toml")
    uv = project["tool"]["uv"]

    assert uv["required-version"] == ">=0.11.33,<0.14"
    assert set(uv["environments"]) == {
        "sys_platform == 'darwin'",
        "sys_platform == 'linux'",
    }
    assert uv["build-constraint-dependencies"] == ["setuptools==84.0.0"]

    lock = _toml("uv.lock")
    assert set(lock["supported-markers"]) == set(uv["environments"])
    assert lock["manifest"]["build-constraints"] == [
        {"name": "setuptools", "specifier": "==84.0.0"}
    ]

    packages = {package["name"]: package for package in lock["package"]}
    suffix_data = packages["publicsuffixlist"]
    assert suffix_data["source"] == {"registry": "https://pypi.org/simple"}
    assert suffix_data["sdist"]["hash"].startswith("sha256:")
    assert suffix_data["wheels"]
    assert all(wheel["hash"].startswith("sha256:") for wheel in suffix_data["wheels"])
    assert "pyobjc-framework-webkit" in packages


def test_dependabot_has_bounded_discovery_and_cooldowns() -> None:
    config = yaml.safe_load(
        (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
    )
    updates = {entry["package-ecosystem"]: entry for entry in config["updates"]}

    assert len(config["updates"]) == 3
    assert set(updates) == {"uv", "github-actions", "pip"}
    assert updates["uv"]["directory"] == "/"
    assert updates["uv"]["exclude-paths"] == ["evals/**"]
    assert updates["uv"]["open-pull-requests-limit"] == 2
    assert updates["uv"]["versioning-strategy"] == "increase-if-necessary"
    assert updates["uv"]["allow"] == [
        {
            "dependency-type": "direct",
            "update-types": [
                "version-update:semver-minor",
                "version-update:semver-patch",
            ],
        }
    ]
    assert "groups" not in updates["uv"]
    assert updates["pip"]["directory"] == "/evals"
    assert updates["pip"]["open-pull-requests-limit"] == 1
    assert updates["pip"]["groups"] == {"eval-harness": {"patterns": ["*"]}}
    assert {
        "dependency-name": "agent-client-protocol",
        "update-types": ["version-update:semver-major"],
    } in updates["pip"]["ignore"]
    assert updates["github-actions"]["open-pull-requests-limit"] == 1
    assert "groups" not in updates["github-actions"]
    assert "groups" not in config
    assert "registries" not in config
    assert {name: entry["cooldown"]["default-days"] for name, entry in updates.items()} == {
        "uv": 7,
        "pip": 3,
        "github-actions": 7,
    }


def test_eval_automerge_is_limited_to_the_dependabot_eval_group() -> None:
    workflow = (ROOT / ".github/workflows/dependabot-eval-automerge.yml").read_text(
        encoding="utf-8"
    )
    config = yaml.safe_load(workflow)
    assert config["on"] == {
        "pull_request": {"types": ["opened", "synchronize", "reopened"], "branches": ["main"]}
    }
    assert config["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert "dependabot/fetch-metadata@25dd0e34f4fe68f24cc83900b1fe3fe149efef98" in workflow
    assert "eval-harness" in workflow
    assert "evals/requirements.txt" in workflow
    assert "pull_request_target" not in workflow


@pytest.mark.parametrize(
    ("dependency_group", "changed_files", "should_merge"),
    [
        pytest.param("eval-harness", "evals/requirements.txt", True, id="eval-only"),
        pytest.param("", "evals/requirements.txt", False, id="ungrouped"),
        pytest.param("other-group", "evals/requirements.txt", False, id="other-group"),
        pytest.param(
            "eval-harness", "evals/requirements.txt\nuv.lock", False, id="mixed-files"
        ),
        pytest.param("eval-harness", "uv.lock", False, id="runtime-only"),
        pytest.param("eval-harness", "", False, id="no-changes"),
        pytest.param("eval-harness", None, False, id="diff-fails"),
    ],
)
def test_eval_automerge_run_block(
    tmp_path: Path,
    dependency_group: str,
    changed_files: str | None,
    should_merge: bool,
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is unavailable")

    config = yaml.safe_load(
        (ROOT / ".github/workflows/dependabot-eval-automerge.yml").read_text(
            encoding="utf-8"
        )
    )
    step = next(
        step
        for step in config["jobs"]["auto-merge"]["steps"]
        if step.get("name") == "Enable auto-merge for eval-harness updates"
    )

    git_stub = tmp_path / "git"
    git_stub.write_text(
        """#!/bin/sh
printf '%s\\000' "$@" >> git.log
[ "$1" = diff ] && [ "$STUB_GIT_FAIL" = 0 ] || exit 1
[ -z "$STUB_CHANGED_FILES" ] || printf '%s\\n' "$STUB_CHANGED_FILES"
""",
        encoding="utf-8",
    )
    git_stub.chmod(0o755)
    gh_stub = tmp_path / "gh"
    gh_stub.write_text(
        """#!/bin/sh
printf '%s\\000' "$@" >> gh.log
exit 0
""",
        encoding="utf-8",
    )
    gh_stub.chmod(0o755)

    base_sha = "a" * 40
    head_sha = "b" * 40
    pr_url = "https://github.example/Jongtae/Still/pull/123"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.pathsep.join((str(tmp_path), os.defpath)),
            "DEPENDENCY_GROUP": dependency_group,
            "BASE_SHA": base_sha,
            "HEAD_SHA": head_sha,
            "PR_URL": pr_url,
            "GH_TOKEN": "stub-token",
            "STUB_CHANGED_FILES": changed_files or "",
            "STUB_GIT_FAIL": "1" if changed_files is None else "0",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )

    gh_log = tmp_path / "gh.log"
    if should_merge:
        assert gh_log.read_text(encoding="utf-8").removesuffix("\0").split("\0") == [
            "pr",
            "merge",
            "--auto",
            "--squash",
            pr_url,
            "--match-head-commit",
            head_sha,
        ]
    else:
        assert not gh_log.exists()

    if changed_files is not None:
        assert result.returncode == 0, result.stderr
    if dependency_group == "eval-harness":
        git_args = (tmp_path / "git.log").read_text(encoding="utf-8").split("\0")
        assert f"{base_sha}...{head_sha}" in git_args


def test_dependabot_contract_describes_bounded_promotion() -> None:
    contract = (ROOT / "docs/dependency-update-contract.en.md").read_text(
        encoding="utf-8"
    )
    assert "The root `uv` entry excludes `evals/**`." in contract
    assert "The `pip` entry for `/evals` checks `evals/requirements.txt`" in contract
    contract = " ".join(contract.split())
    assert "Only the `eval-harness` workflow uses auto-merge and a repository write token" in contract
    assert "The cooldown is 7 days for root `uv`, 3 days for `/evals` pip and 7 days for GitHub Actions" in contract
    assert "`dependabot-eval-automerge.yml` enables auto-merge after required CI" in contract
    assert "Root `uv` and Actions PRs go through maintainer promotion." in contract
    assert "The gate records `Adopt` when Dependabot opened the PR, authored every commit, and changed only dependency manifests or locks." in contract
    assert "Keep major updates separate." in contract
    assert "Never apply packages to production from discovery." in contract


def test_validation_uses_the_pinned_resolver_with_read_only_permissions() -> None:
    for relative_path in (
        ".github/workflows/validate.yml",
        ".github/workflows/full-validate.yml",
    ):
        workflow = (ROOT / relative_path).read_text(encoding="utf-8")
        assert f"astral-sh/setup-uv@{SETUP_UV_REF}" in workflow
        assert f"version: '{UV_VERSION}'" in workflow
        # Both run the whole suite (#234), so both sync every extra, locked to the pinned resolver.
        assert "uv sync --locked --extra mcp-host --extra schema-validation --extra a2a --group dev" in workflow
        assert "permissions:\n  contents: read" in workflow
        assert "pull_request_target" not in workflow
        assert "contents: write" not in workflow


def _dependency_closure(packages: dict, roots: list[dict]) -> set[str]:
    """Follow the locked required edges, without opting into another extra."""
    closure: set[str] = set()
    pending = [edge["name"] for edge in roots]
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        pending.extend(edge["name"] for edge in packages[name].get("dependencies", []))
    return closure


def test_mcp_sdk_is_exact_and_host_only_in_the_resolved_package_graph() -> None:
    project = _toml("pyproject.toml")["project"]
    assert project["optional-dependencies"]["mcp-host"] == [f"mcp=={MCP_VERSION}", "claude-agent-sdk==0.2.168"]
    assert f"mcp-types=={MCP_VERSION}" in project["dependencies"]
    assert not any(dependency.split("=")[0] == "mcp" for dependency in project["dependencies"])

    packages = {package["name"]: package for package in _toml("uv.lock")["package"]}
    root = packages["personal-agentos"]
    assert root["optional-dependencies"]["mcp-host"] == [{"name": "claude-agent-sdk"}, {"name": "mcp"}]
    assert {"name": "mcp", "marker": "extra == 'mcp-host'", "specifier": "==2.3.0"} in root["metadata"]["requires-dist"]
    base = _dependency_closure(packages, root["dependencies"])
    host = _dependency_closure(packages, root["optional-dependencies"]["mcp-host"])
    sdk_only = {
        "claude-agent-sdk", "sniffio", "mcp", "click",
        "opentelemetry-api", "pyjwt", "python-multipart", "sse-starlette",
        "starlette", "uvicorn",
    }
    # #121: the Telegram transport's HTTP client and its closure are base packages.
    telegram_http = {"httpx2", "httpcore2", "h11", "anyio", "idna", "truststore"}
    assert sdk_only <= host
    assert not sdk_only & base
    assert telegram_http <= base & host
    assert {"name": "httpx2", "specifier": ">=2.13.1,<3"} in root["metadata"]["requires-dist"]
    assert "mcp-types" in base & host
    for name in ("mcp", "mcp-types"):
        assert packages[name]["version"] == MCP_VERSION
        assert packages[name]["source"] == {"registry": "https://pypi.org/simple"}
    assert packages["mcp"]["wheels"][0]["hash"] == "sha256:dd0c44c089d16453e8ae31a3877a0054d7a2314caaa81f5e0541b9b1734b2377"
    assert packages["mcp"]["sdist"]["hash"] == "sha256:8b147a50441cf059dc88c684e0aeed3687f0aa0f39c6cde7b90330effd2b34d8"


def test_host_profile_executes_the_pinned_public_sdk_apis() -> None:
    from mcp.server.stdio import stdio_server
    from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher

    assert version("mcp") == MCP_VERSION
    assert version("mcp-types") == MCP_VERSION
    assert callable(stdio_server)
    assert callable(JSONRPCDispatcher)

    # Exercise setuptools' installed metadata, not only the source manifest.
    sdk = next(
        Requirement(item) for item in requires("personal-agentos") or []
        if Requirement(item).name == "mcp"
    )
    assert str(sdk.specifier) == f"=={MCP_VERSION}"
    assert sdk.marker is not None
    assert sdk.marker.evaluate({"extra": "mcp-host"})
    assert not sdk.marker.evaluate({"extra": ""})
