"""Verify ORF README has correct format counts and version.

- Check MD backfill claims 16 formats
- Check XLIFF backfill says ODT (not ODF)
- Check Project Status version matches the installed ORF release
"""

from importlib.metadata import metadata
from importlib.metadata import version as _dist_version

import pytest


def _orf_readme_text() -> str:
    """The ORF README as shipped in the installed release.

    suite#502 removed the member source trees, so the README is no longer a
    file in this repo; it travels inside the wheel's metadata.
    """
    return metadata("omni-re-formatter").get("Description") or ""


def test_md_backfill_16_formats():
    """MD backfill section must list exactly 16 formats."""
    text = _orf_readme_text()
    assert "MD backfill: 16 formats" in text, (
        "Expected 'MD backfill: 16 formats' in ORF README"
    )

    # Verify all 16 format names appear somewhere in the file
    expected_formats = [
        "DOCX", "ODT", "EPUB", "HTML", "RTF", "PDF", "PPTX",
        "ICML", "SRT", "XLSX", "CSV", "JSON", "XML", "IPYNB",
        "EML", "MSG",
    ]
    for fmt in expected_formats:
        assert fmt in text, f"Format {fmt} not found in ORF README"


def test_xliff_backfill_odt_not_odf():
    """XLIFF backfill should use ODT, not the typo ODF."""
    text = _orf_readme_text()
    assert "ODF" not in text, (
        "ORF README still contains stale 'ODF' typo (should be 'ODT')"
    )
    assert "ODT" in text, "ORF README missing 'ODT' in format lists"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ORF-side doc defect, not a suite defect: the omni-re-formatter 0.5.0 "
        "wheel ships a README whose Project Status still reads v0.4.17. The "
        "suite#502 sweep cannot fix it here because the README belongs to ORF. "
        "Remove this marker once ORF re-releases with a bumped README."
    ),
)
def test_project_status_version():
    """Project Status section must reflect the ORF version actually installed."""
    text = _orf_readme_text()
    expected = f"Project Status (v{_dist_version('omni-re-formatter')})"
    assert expected in text, f"Expected {expected!r} in ORF README"
