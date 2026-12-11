"""Test P1-T3: Version SSOT and P1-T4: COMPATIBILITY.md unification.

Ensures:
- VERSION_COMPATIBILITY.md is removed (it duplicated COMPATIBILITY.md and was stale)
- COMPATIBILITY.md reflects the versions the suite actually consumes
- sync_version_docs.py does not reference the deleted file

Suite#502 retired the member source trees; the consumed version is the
installed PyPI release (pinned in the suite pyproject), so the data source is
``importlib.metadata`` instead of ``Omni_*/pyproject.toml``. The assertion
(COMPATIBILITY.md shows the consumed version in its matrix) is unchanged.
"""
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _installed_version(distribution: str) -> str:
    """Read the version of the installed member release."""
    return metadata.version(distribution)


class TestP1T4VersionCompatRemoved:
    """P1-T4: VERSION_COMPATIBILITY.md should be removed."""

    def test_version_compatibility_md_does_not_exist(self):
        """VERSION_COMPATIBILITY.md duplicates COMPATIBILITY.md and was out of date."""
        vc = REPO_ROOT / "VERSION_COMPATIBILITY.md"
        assert not vc.exists(), (
            f"VERSION_COMPATIBILITY.md still exists at {vc}. "
            f"It duplicates COMPATIBILITY.md and was last updated 2026-06-22. "
            f"Delete it to avoid conflicting version info."
        )

    def test_sync_version_docs_does_not_reference_version_compatibility(self):
        """sync_version_docs.py should not reference the deleted VERSION_COMPATIBILITY.md."""
        sync = REPO_ROOT / "scripts" / "sync_version_docs.py"
        content = sync.read_text(encoding="utf-8")
        assert "VERSION_COMPATIBILITY" not in content, (
            "sync_version_docs.py still references VERSION_COMPATIBILITY.md. "
            "Remove these references since the file is deleted."
        )


class TestP1T3VersionSSOT:
    """P1-T3: COMPATIBILITY.md should reflect actual pyproject.toml versions."""

    def test_compatibility_md_ol_version_matches_pyproject(self):
        """COMPATIBILITY.md latest row should show the consumed OL version."""
        ol_version = _installed_version("omni-localizer")
        compat = REPO_ROOT / "COMPATIBILITY.md"
        content = compat.read_text(encoding="utf-8")
        # The latest Suite row in the compatibility matrix should have the current OL version
        # Check that OL version appears somewhere in the matrix (not just in example commands)
        matrix_lines = [
            line for line in content.splitlines()
            if line.startswith("|") and ol_version in line
        ]
        assert matrix_lines, (
            f"OL version {ol_version} not found in any row of COMPATIBILITY.md matrix. "
            f"Latest row still shows old version. Update COMPATIBILITY.md."
        )

    def test_compatibility_md_opp_version_matches_pyproject(self):
        """COMPATIBILITY.md latest row should show the consumed OPP version."""
        opp_version = _installed_version("omni-pre-processor")
        compat = REPO_ROOT / "COMPATIBILITY.md"
        content = compat.read_text(encoding="utf-8")
        matrix_lines = [
            line for line in content.splitlines()
            if line.startswith("|") and opp_version in line
        ]
        assert matrix_lines, (
            f"OPP version {opp_version} not found in any row of COMPATIBILITY.md matrix. "
            f"Update COMPATIBILITY.md."
        )

    def test_compatibility_md_orf_version_matches_pyproject(self):
        """COMPATIBILITY.md latest row should show the consumed ORF version."""
        orf_version = _installed_version("omni-re-formatter")
        compat = REPO_ROOT / "COMPATIBILITY.md"
        content = compat.read_text(encoding="utf-8")
        matrix_lines = [
            line for line in content.splitlines()
            if line.startswith("|") and orf_version in line
        ]
        assert matrix_lines, (
            f"ORF version {orf_version} not found in any row of COMPATIBILITY.md matrix. "
            f"Update COMPATIBILITY.md."
        )
