"""Verify version consistency across the Omni Suite.

Checks that:
1. The suite ``VERSION`` file matches ``omni_suite/__init__.py`` fallback version
2. The suite ``pyproject.toml`` version matches ``VERSION`` file
3. The installed OPP/OL/ORF distribution versions match the exact pins
   declared in the suite ``pyproject.toml`` (the consumer contract).

Suite#502 retired the in-workspace member-repo source trees; the suite now
consumes OPP/OL/ORF as PyPI releases pinned in ``pyproject.toml``. The
member-repo source-tree version checks (``Omni_*/pyproject.toml`` vs
``Omni_*/src/*/__init__.py``) therefore no longer apply here — that drift is
owned by each member repo's own CI. This test instead guards the contract the
suite actually owns: the installed release matches the declared pin.
"""

from __future__ import annotations

import re
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# File paths
SUITE_VERSION_FILE = ROOT / "VERSION"
SUITE_PYPROJECT = ROOT / "pyproject.toml"
SUITE_INIT = ROOT / "omni_suite" / "__init__.py"

# Regex patterns
_TOML_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"')
_INIT_FALLBACK_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')
# Exact pin in the suite dependency list, e.g. "omni-pre-processor==0.10.0"
_PIN_RE = re.compile(r'"(omni-pre-processor|omni-localizer|omni-re-formatter)==([^"]+)"')


def _read_version_from_file(path: Path) -> str | None:
    """Read a version string from a file, skipping comment/blank lines."""
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return None


def _parse_toml_version(path: Path) -> str | None:
    """Extract ``version = "X.Y.Z"`` from a pyproject.toml file."""
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _TOML_VERSION_RE.match(line.strip())
        if m:
            return m.group(1)
    return None


def _parse_init_fallback(path: Path) -> str | None:
    """Extract the fallback ``__version__ = "X.Y.Z"`` from an __init__.py.

    Looks for the fallback string, not the importlib.metadata path.
    """
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        # Skip lines with importlib.metadata
        if "importlib.metadata" in line:
            continue
        m = _INIT_FALLBACK_RE.search(line)
        if m:
            return m.group(1)
    return None


def _suite_pinned_versions() -> dict[str, str]:
    """Return {distribution-name: pinned-version} from the suite pyproject."""
    text = SUITE_PYPROJECT.read_text(encoding="utf-8")
    pins = {name: ver for name, ver in _PIN_RE.findall(text)}
    return pins


# ── Suite-level consistency ─────────────────────────────────────────────


def test_suite_version_file_exists():
    """VERSION file must exist."""
    assert SUITE_VERSION_FILE.exists(), f"Missing suite VERSION file: {SUITE_VERSION_FILE}"


def test_suite_pyproject_version_matches_version_file():
    """pyproject.toml version must match VERSION file."""
    pyproject_ver = _parse_toml_version(SUITE_PYPROJECT)
    version_file_ver = _read_version_from_file(SUITE_VERSION_FILE)
    assert pyproject_ver is not None, f"Cannot parse version from {SUITE_PYPROJECT}"
    assert version_file_ver is not None, f"Cannot read {SUITE_VERSION_FILE}"
    assert pyproject_ver == version_file_ver, (
        f"Suite pyproject.toml version '{pyproject_ver}' != "
        f"VERSION file '{version_file_ver}'"
    )


def test_suite_init_fallback_matches_version_file():
    """omni_suite/__init__.py fallback version must match VERSION file."""
    init_ver = _parse_init_fallback(SUITE_INIT)
    version_file_ver = _read_version_from_file(SUITE_VERSION_FILE)
    assert init_ver is not None, f"Cannot parse fallback version from {SUITE_INIT}"
    assert version_file_ver is not None, f"Cannot read {SUITE_VERSION_FILE}"
    assert init_ver == version_file_ver, (
        f"Suite __init__.py fallback '{init_ver}' != "
        f"VERSION file '{version_file_ver}'"
    )


# ── Member release pin contract (suite#502) ─────────────────────────────
# These replaced the former source-tree checks (Omni_*/pyproject.toml vs
# Omni_*/src/*/__init__.py). The suite no longer carries member source trees;
# it consumes released packages, so the contract is: installed == pinned.


def _assert_installed_matches_pin(dist_name: str) -> None:
    pins = _suite_pinned_versions()
    assert dist_name in pins, (
        f"Suite pyproject.toml has no exact pin for '{dist_name}'; "
        f"expected a line like \"{dist_name}==X.Y.Z\""
    )
    pinned = pins[dist_name]
    installed = metadata.version(dist_name)
    assert installed == pinned, (
        f"Installed {dist_name}=={installed} does not match the suite "
        f"pyproject.toml pin {dist_name}=={pinned}. Update the pin or "
        f"reinstall the declared release."
    )


def test_opp_installed_version_matches_suite_pin():
    """Installed omni-pre-processor version must match the suite pin (suite#502)."""
    _assert_installed_matches_pin("omni-pre-processor")


def test_ol_installed_version_matches_suite_pin():
    """Installed omni-localizer version must match the suite pin (suite#502)."""
    _assert_installed_matches_pin("omni-localizer")


def test_orf_installed_version_matches_suite_pin():
    """Installed omni-re-formatter version must match the suite pin (suite#502)."""
    _assert_installed_matches_pin("omni-re-formatter")
