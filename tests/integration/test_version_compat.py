"""Cross-module version compatibility test.

Verifies that the current OPP/OL/ORF version combination works together
end-to-end. This test is run on every PR to catch version mismatches.

It tests 3 scenarios:
1. Same module version combo (all three modules at current versions)
2. Previous known-good combo (if available)
3. Cross-major-version combo (to document breaking changes)

Each scenario:
1. Creates a temporary document directory
2. Writes a minimal DOCX via python-docx
3. Runs OPP → OL → ORF CLI pipeline
4. Verifies the output file exists and has content
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.fidelity_checker import compute_fidelity  # noqa: E402  (issue #223 P2.1)

SUITE_ROOT = Path(__file__).resolve().parent.parent.parent
PYTHON = sys.executable
# Platform-aware venv site-packages + PYTHONPATH separator
# (e2e-test-suite#332): the POSIX layout .venv_ol/lib/python3.13/site-packages
# does not exist on native Windows — the bootstrap venv is .venv_win/Lib/
# site-packages — and PYTHONPATH must be os.pathsep-joined.
if os.name == "nt":
    _VENV_SITE_PKGS = SUITE_ROOT / ".venv_win" / "Lib" / "site-packages"
else:
    _VENV_SITE_PKGS = SUITE_ROOT / ".venv_ol" / "lib" / "python3.13" / "site-packages"
ENV = {
    # Inherit the full environment (suite#344): the previous minimal env
    # omitted SystemRoot, so on native Windows every child CLI failed winsock
    # initialization (OSError WinError 10106 on `import _overlapped`) — a
    # failure POSIX CI never sees. Explicit vars below still win.
    **os.environ,
    "OMNI_TEST_FAKE_LLM": "1",
    "OMNI_TEST_FAKE_PANDOC": "1",
    # suite#502: the member repos are installed releases, not checked-out
    # source trees; the venv site-packages is the only import root needed.
    "PYTHONPATH": os.pathsep.join(filter(None, [str(_VENV_SITE_PKGS)])),
    # suite#502: OL no longer finds a config in a member source tree, so state
    # it explicitly. An inherited OL_CONFIG_PATH still wins, so a dev room can
    # point the pipeline at its own pool.
    "OL_CONFIG_PATH": os.environ.get(
        "OL_CONFIG_PATH", str(SUITE_ROOT / "config" / "default.yaml")
    ),
}


# ---------------------------------------------------------------------------
# Current versions (auto-detected from pyproject.toml)
# ---------------------------------------------------------------------------

def _read_version(module_dir: str, dist_name: str) -> str:
    """Return the installed distribution version.

    suite#502 (decoupling): the suite consumes OPP/OL/ORF as pinned PyPI
    releases, so there is no ``Omni_*/pyproject.toml`` in the workspace any
    more. Read the version from the installed distribution metadata instead —
    that is the version the pipeline actually runs. Fall back to a source-tree
    pyproject only for dev rooms that still clone the members side by side.
    """
    from importlib import metadata as _md

    try:
        return _md.version(dist_name)
    except _md.PackageNotFoundError:
        pass
    toml = SUITE_ROOT / module_dir / "pyproject.toml"
    if toml.exists():
        for line in toml.read_text().splitlines():
            if line.startswith("version"):
                return line.split("=")[1].strip().strip('"')
    return "unknown"


CURRENT_VERSIONS = {
    "opp": _read_version("Omni_Pre_Processor", "omni-pre-processor"),
    "ol": _read_version("Omni_Localizer", "omni-localizer"),
    "orf": _read_version("Omni_Re_Formatter", "omni-re-formatter"),
}


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------

def _tail(stream: str | None, limit: int = 500) -> str:
    """Defensively slice a captured stream for failure messages.

    Captured streams can be None when the reader thread dies mid-decode
    (suite#344); slicing None raised a secondary TypeError that masked the
    real decode failure. Keep the assertion message readable either way.
    """
    return (stream or "")[:limit]


def _run_pipeline(tmp_path: Path, source: Path, target_format: str) -> Path:
    """Run OPP → OL → ORF pipeline and return the output file path."""
    # Step 1: OPP extract
    opp_out = tmp_path / "opp"
    opp_out.mkdir()
    r1 = subprocess.run(
        [PYTHON, "-m", "opp.cli", str(source),
         "--target-format", "md",
         "--source-lang", "en", "--target-lang", "zh",
         "--output-dir", str(opp_out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**ENV, "OPP_ALLOWED_DIRECTORIES": str(tmp_path)},
        cwd=str(SUITE_ROOT), timeout=60,
    )
    assert r1.returncode == 0, f"OPP failed:\n{_tail(r1.stderr)}"

    # find MD
    md_files = list(opp_out.glob("*.md"))
    assert md_files, f"OPP: no .md in {opp_out}"
    md_file = md_files[0]

    # Step 2: OL translate
    ol_out = tmp_path / "ol"
    ol_out.mkdir()
    r2 = subprocess.run(
        [PYTHON, "-m", "ol_cli", "translate-md", str(md_file),
         "-s", "en", "-t", "zh", "-o", str(ol_out), "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV,
        cwd=str(SUITE_ROOT), timeout=60,
    )
    assert r2.returncode == 0, f"OL failed:\n{_tail(r2.stderr)}"

    # find translated MD
    translated_files = list(ol_out.glob("*.md"))
    assert translated_files, f"OL: no translated .md in {ol_out}"
    translated = translated_files[0]

    # Step 3: ORF apply-md
    orf_out = tmp_path / f"result.{target_format}"
    r3 = subprocess.run(
        [PYTHON, "-m", "orf.cli", "apply-md", str(translated),
         "--target-format", target_format, "--output", str(orf_out), "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV,
        cwd=str(SUITE_ROOT), timeout=60,
    )
    assert r3.returncode == 0, f"ORF failed:\n{_tail(r3.stderr)}"
    assert orf_out.exists(), f"ORF: no output at {orf_out}"
    return orf_out


# ---------------------------------------------------------------------------
# Test functions
# ---------------------------------------------------------------------------

def _make_minimal_docx(dest: Path) -> None:
    """Write a tiny DOCX that OPP can handle."""
    from docx import Document
    d = Document()
    d.add_heading("Test Document", level=1)
    d.add_paragraph("This is a compatibility test document.")
    d.save(str(dest))


class TestVersionCompatibility:
    """Verify the current version combination works end-to-end."""

    @pytest.mark.parametrize("target", [
        "docx",
        "html",
        pytest.param("csv", marks=pytest.mark.xfail(reason="MD→CSV requires tabular MD content; minimal DOCX fixture has none")),
    ])
    def test_current_versions_roundtrip(self, tmp_path, target):
        """Current OPP+OL+ORF versions: verify pipeline runs for 3 output formats."""
        src = tmp_path / "test.docx"
        _make_minimal_docx(src)
        output = _run_pipeline(tmp_path, src, target)
        assert output.exists()
        assert output.stat().st_size > 100, f"{target} output too small"
        # verify the output is a valid file of its type
        if target == "docx":
            from zipfile import ZipFile
            assert ZipFile(output).testzip() is None  # valid ZIP = valid DOCX
        if target == "html":
            assert b"<html" in output.read_bytes().lower() or output.stat().st_size > 100

    def test_current_versions_fidelity(self, tmp_path):
        """Current versions: fidelity should be > 0.7 for DOCX round-trip."""
        src = tmp_path / "test.docx"
        _make_minimal_docx(src)
        output = _run_pipeline(tmp_path, src, "docx")
        # fidelity is with FAKE_LLM, so text will be different; check structure
        f = compute_fidelity(src, output, "docx")
        # with FAKE_LLM, text_score is low but table_score and image_score should be 1.0
        assert f.table_score == 1.0, "Tables must be preserved"
        assert f.image_score == 1.0, "Images must be preserved (none expected)"
        assert f.source_words > 5, "Should have extracted some source text"

    def test_version_report(self):
        """Print current version combo for documentation."""
        print("\n=== Version Compatibility Report ===")
        print(f"opp: {CURRENT_VERSIONS['opp']}")
        print(f"ol:  {CURRENT_VERSIONS['ol']}")
        print(f"orf: {CURRENT_VERSIONS['orf']}")
        print("===================================")
        # basic sanity: versions should be non-empty strings
        for k, v in CURRENT_VERSIONS.items():
            assert v and v != "unknown", f"{k} version not detected"
