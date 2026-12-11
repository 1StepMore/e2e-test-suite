"""Verify that version tables in AGENTS.md and README.md match source code.

This test reads version numbers from:
  - AGENTS.md version table
  - README.md 环境说明 table
  - Each sub-repo's pyproject.toml (the source of truth)
  - The root VERSION file

It asserts that documented versions match the actual source versions.
"""

import re
from pathlib import Path

import pytest

# Project root
ROOT = Path(__file__).resolve().parent.parent

# suite#502: the member source trees are gone from this repo, so a member's
# version now comes from its installed pinned release. The suite itself is
# still built from this tree, so its own pyproject.toml stays the source.
MODULE_PYPROJECT = {
    "Omni_Suite": ROOT / "pyproject.toml",
}

MODULE_DIST = {
    "OPP": "omni-pre-processor",
    "OL": "omni-localizer",
    "ORF": "omni-re-formatter",
}

# Table-row → component key mapping for AGENTS.md
AGENTS_TABLE_ROWS = {
    "Omni_Suite": "Omni_Suite",
    "OPP": "OPP",
    "OL": "OL",
    "ORF": "ORF",
}

# Table-row → component key mapping for README.md 环境说明
README_TABLE_ROWS = {
    "OPP": "OPP",
    "OL": "OL",
    "ORF": "ORF",
    "Omni_Suite": "Omni_Suite",
}


def _read_pyproject_version(pyproject_path: Path) -> str:
    """Extract version string from a pyproject.toml file."""
    text = pyproject_path.read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise ValueError(f"Could not find version in {pyproject_path}")
    return m.group(1)


def _read_module_version(component: str) -> str:
    """Return the version a component actually ships.

    Members resolve from their installed release; the suite resolves from
    its own pyproject.toml.
    """
    if component in MODULE_DIST:
        from importlib.metadata import version as _dist_version

        return _dist_version(MODULE_DIST[component])
    return _read_pyproject_version(MODULE_PYPROJECT[component])


def _parse_agents_version_table(text: str) -> dict[str, str]:
    """Parse the AGENTS.md version table into {component: version}.

    Table format (markdown):
      | Component | Version | Status |
      |---|---|---|
      | Omni_Suite | v0.4.0 | ... |
      | OPP | v0.9.0 | ... |
    """
    versions: dict[str, str] = {}
    # Find the version table: starts with | Component | Version | Status |
    # then |---|---|---|, then data rows
    in_table = False
    for line in text.splitlines():
        if line.startswith("| Component | Version | Status |"):
            in_table = True
            continue
        if in_table and line.startswith("|---"):
            continue
        if in_table and line.startswith("| "):
            # End of table?
            if line.startswith("| `") or line.startswith("|**"):
                break
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 4:
                component = parts[1]
                version = parts[2].lstrip("v")
                versions[component] = version
            # Check if next line is still a table row or end
        elif in_table and not line.startswith("|"):
            break
    return versions


def _parse_readme_version_table(text: str) -> dict[str, str]:
    """Parse the README.md 环境说明 table into {component: version}.

    Table format (markdown):
      | 组件 | 路径 | 版本 / SHA |
      |------|------|------|
      | OPP | `Omni_Pre_Processor/` | v0.6.6 |
    """
    versions: dict[str, str] = {}
    in_table = False
    for line in text.splitlines():
        if "| 组件 | 路径 | 版本 / SHA |" in line:
            in_table = True
            continue
        if in_table and line.startswith("|---"):
            continue
        if in_table and line.startswith("| "):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 4:
                component = parts[1]
                version_cell = parts[3]
                # Remove leading v prefix
                version = version_cell.lstrip("v")
                versions[component] = version
        elif in_table and not line.startswith("|"):
            break
    return versions


# ── Tests ──────────────────────────────────────────────────────────


def test_agents_md_version_table():
    """AGENTS.md version table matches pyproject.toml versions."""
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    doc_versions = _parse_agents_version_table(agents_text)

    for component, row_key in AGENTS_TABLE_ROWS.items():
        doc_ver = doc_versions.get(row_key)
        assert doc_ver is not None, (
            f"Component '{row_key}' not found in AGENTS.md version table"
        )
        actual_ver = _read_module_version(component)
        assert doc_ver == actual_ver, (
            f"AGENTS.md lists {component} v{doc_ver} "
            f"but pyproject.toml has v{actual_ver}"
        )


def test_readme_version_table():
    """README.md 环境说明 version table matches pyproject.toml versions."""
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    doc_versions = _parse_readme_version_table(readme_text)

    for component, row_key in README_TABLE_ROWS.items():
        doc_ver = doc_versions.get(row_key)
        assert doc_ver is not None, (
            f"Component '{row_key}' not found in README.md version table"
        )
        actual_ver = _read_module_version(component)
        assert doc_ver == actual_ver, (
            f"README.md lists {component} v{doc_ver} "
            f"but pyproject.toml has v{actual_ver}"
        )


def test_agents_version_tagline():
    """AGENTS.md tagline (vX · vY · vZ) matches actual versions."""
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    _parse_agents_version_table(agents_text)

    # Build expected tagline pattern from pyproject toml
    suite_ver = _read_module_version("Omni_Suite")
    opp_ver = _read_module_version("OPP")
    ol_ver = _read_module_version("OL")
    orf_ver = _read_module_version("ORF")

    expected_tagline = f"v{opp_ver} · v{ol_ver} · v{orf_ver} · v{suite_ver}."

    # Find the tagline — it's the line right after the version table
    lines = agents_text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("v") and "·" in line and line.strip().endswith("."):
            actual_tagline = line.strip()
            assert actual_tagline == expected_tagline, (
                f"AGENTS.md tagline mismatch:\n"
                f"  Actual:   {actual_tagline}\n"
                f"  Expected: {expected_tagline}\n"
                f"  (from pyproject.toml: OPP v{opp_ver}, OL v{ol_ver}, "
                f"ORF v{orf_ver}, Suite v{suite_ver})"
            )
            return

    pytest.fail("Could not find version tagline in AGENTS.md")


def test_readme_version_tagline():
    """README.md version tagline matches actual versions."""
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    _parse_readme_version_table(readme_text)

    suite_ver = _read_module_version("Omni_Suite")
    opp_ver = _read_module_version("OPP")
    ol_ver = _read_module_version("OL")
    orf_ver = _read_module_version("ORF")

    expected_tagline = f"v{opp_ver} · v{ol_ver} · v{orf_ver} · v{suite_ver}"

    lines = readme_text.splitlines()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("v") and "·" in stripped:
            # Check if this looks like a version tagline (not a version table row)
            actual_tagline = stripped
            assert actual_tagline.startswith(expected_tagline.rstrip(".")) or \
                   actual_tagline == expected_tagline or \
                   actual_tagline == expected_tagline + "。", (
                f"README.md tagline mismatch:\n"
                f"  Actual:   {actual_tagline}\n"
                f"  Expected: {expected_tagline}\n"
            )
            return

    pytest.fail("Could not find version tagline in README.md")
