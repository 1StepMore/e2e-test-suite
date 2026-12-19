"""Regression tests for e2e#500: the ``Real`` column under ``--real-pandoc``.

``_is_real_conversion()`` used to look only at the output format, so a
pandoc-backed cell was labelled ``Real=no`` even when ``--real-pandoc`` had
removed the ``OMNI_TEST_FAKE_PANDOC`` seam and the artifact really came from
pandoc. The report also kept its "fake seam / meaningless" warning in that run.
"""
from __future__ import annotations

from scripts import format_matrix_verifier as fmv


def _pandoc_cell(status: str = "pass") -> fmv.CellResult:
    """An md-path cell whose output format is pandoc-backed."""
    return fmv.CellResult("docx", "docx", "md", status, 1.0, fidelity=0.9)


def _real_column(markdown: str) -> str:
    """The ``Real`` column of the single data row in the matrix table."""
    rows = [
        line for line in markdown.splitlines()
        if line.startswith("| md |")
    ]
    assert len(rows) == 1, rows
    # | Path | Input | Output | Status | Time | Real | Fid | Detail |
    return [part.strip() for part in rows[0].strip("|").split("|")][5]


class TestIsRealConversion:
    def test_real_pandoc_marks_pandoc_backed_cell_real(self):
        assert fmv._is_real_conversion(_pandoc_cell(), real_pandoc=True) is True

    def test_default_keeps_old_pandoc_backed_verdict(self):
        assert fmv._is_real_conversion(_pandoc_cell()) is False

    def test_real_pandoc_skip_is_not_a_real_conversion(self):
        # A skipped cell produced no artifact, so it is never "real".
        cell = _pandoc_cell(status="skip")
        assert fmv._is_real_conversion(cell, real_pandoc=True) is False


class TestRenderMarkdownRealColumn:
    def _render(self, real_pandoc: bool) -> str:
        result = fmv.MatrixResult()
        result.cells = [_pandoc_cell()]
        return fmv._render_markdown(result, real_pandoc=real_pandoc)

    def test_real_pandoc_run_labels_cell_yes(self):
        assert _real_column(self._render(real_pandoc=True)) == "yes"

    def test_fake_seam_run_still_labels_cell_no(self):
        assert _real_column(self._render(real_pandoc=False)) == "no"

    def test_real_pandoc_run_drops_fake_seam_warning(self):
        md = self._render(real_pandoc=True)
        assert "fake seam" not in md
        assert "meaningless" not in md
        assert "Real pandoc run" in md

    def test_fake_seam_run_keeps_warning(self):
        md = self._render(real_pandoc=False)
        assert "fake seam" in md
