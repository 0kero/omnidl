"""Repository & release hygiene tests (version sync, packaging parity, GitHub governance)."""

from __future__ import annotations

import re
from pathlib import Path

import omnidl
from omnidl.service import OmniDLService
from omnidl.updater import UPDATER_USER_AGENT

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read_pyproject_version() -> str:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match is not None, "version not found in pyproject.toml"
    return match.group(1)


def test_version_single_source_consistency():
    version = _read_pyproject_version()
    assert omnidl.__version__ == version
    assert f"OmniDL-Updater/{version}" == UPDATER_USER_AGENT

    # OmniDLService default app_version tracks omnidl.__version__
    assert OmniDLService.__init__.__kwdefaults__ is not None
    assert OmniDLService.__init__.__kwdefaults__["app_version"] == version

    # Inno Setup fallback version matches pyproject.toml
    iss_text = (REPO_ROOT / "installer" / "omnidl.iss").read_text(encoding="utf-8")
    assert f'#define MyAppVersion "{version}"' in iss_text

    # WebUI index.html title & sidebar badge match pyproject.toml
    index_html = (REPO_ROOT / "src" / "omnidl" / "webui" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert f"<title>OmniDL v{version}</title>" in index_html
    assert f">v{version}</div>" in index_html


def test_webui_scripts_exist_and_verified_in_release_workflow():
    static_dir = REPO_ROOT / "src" / "omnidl" / "webui" / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    script_names = re.findall(r'<script\s+src="([^"]+\.js)"', index_html)
    assert script_names, "No JS script tags found in WebUI index.html"

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for name in script_names:
        assert (static_dir / name).is_file(), f"Missing WebUI static script: {name}"
        assert f"static\\{name}" in release_yml, (
            f"WebUI script {name} is missing from release.yml bundle verification"
        )


def test_github_issue_templates_have_no_legacy_duplicates():
    tpl_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    assert (tpl_dir / "bug_report.yml").is_file()
    assert (tpl_dir / "feature_request.yml").is_file()
    assert (tpl_dir / "config.yml").is_file()
    assert not list(tpl_dir.glob("*.md")), "Legacy .md issue templates must not coexist with .yml"


def test_core_governance_files_and_clean_readme():
    required_files = [
        "README.md",
        "LICENSE",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "CHANGELOG.md",
        ".gitattributes",
        ".github/dependabot.yml",
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
    ]
    for rel in required_files:
        assert (REPO_ROOT / rel).is_file(), f"Missing repository file: {rel}"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Add your screenshots" not in readme
    assert "docs/screenshots/" not in readme

    version = _read_pyproject_version()
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog

    iss = (REPO_ROOT / "installer" / "omnidl.iss").read_text(encoding="utf-8")
    assert "function InitializeSetup(): Boolean;" in iss

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "python -m mypy src/omnidl" in release_yml
    assert "prerelease:" in release_yml

