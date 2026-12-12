"""v9 judge: env_missing_markers must not wash a real red into ⛔ (#518).

marker 命中只是降级的必要条件：先算失败面，再谈环境缺；
有失败且失败输出不在声明的 env_missing_outputs 里 ⇒ red。
"""

import importlib.util
import json
from pathlib import Path

_JUDGE_PATH = Path(__file__).resolve().parents[2] / "validation" / "v9" / "judge.py"
_spec = importlib.util.spec_from_file_location("v9_judge", _JUDGE_PATH)
judge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(judge)

_MARKER_LINE = (
    "docx → pdf: SKIP (0.0s)  [no PDF engine (weasyprint/pdflatex/xelatex)]\n"
)
_REAL_FAILURES = ("docx", "odt", "epub", "html", "rtf", "pptx", "icml")


def _matrix(statuses: dict) -> dict:
    return {"cells": [{"outp": outp, "status": status}
                      for outp, status in statuses.items()]}


def _write_cell(tmp_path, *, markers, matrix, only_outputs=("pdf",),
                assert_passed=True):
    cell_dir = tmp_path / "suite-md-docx"
    cell_dir.mkdir()
    (cell_dir / "cmd.txt").write_text("omni-suite pipeline sample.docx\n", encoding="utf-8")
    (cell_dir / "rc.txt").write_text("0\n", encoding="utf-8")
    (cell_dir / "assert.json").write_text(
        json.dumps({"passed": assert_passed,
                    "detail": "failed=7 (need 0); passed=5 (need >= 1)"}),
        encoding="utf-8",
    )
    (cell_dir / "artifacts.txt").write_text("artifacts/matrix.md\n", encoding="utf-8")
    (cell_dir / "conclusion.txt").write_text("打开产物：docx 有正文。\n", encoding="utf-8")
    (cell_dir / "stdout.tail").write_text(_MARKER_LINE, encoding="utf-8")
    if matrix is not None:
        (cell_dir / "artifacts").mkdir()
        (cell_dir / "artifacts" / "matrix.json").write_text(
            json.dumps(matrix), encoding="utf-8"
        )
    cell = {
        "id": "suite-md-docx",
        "quadrant_if_env_missing": "环境缺",
        "env_missing_markers": markers,
    }
    if only_outputs is not None:
        cell["env_missing_outputs"] = list(only_outputs)
    return cell, cell_dir


def test_only_missing_engine_output_failure_is_blocked(tmp_path):
    """失败面为空（pdf 只是 skip）⇒ 仍归环境缺 ⛔。"""
    matrix = _matrix({"pdf": "skip", "docx": "pass", "odt": "pass"})
    cell, cell_dir = _write_cell(tmp_path, markers=["pdflatex"], matrix=matrix)

    state, reason = judge.judge_cell(cell, cell_dir)

    assert state == "blocked"
    assert "环境缺" in reason


def test_real_failures_with_marker_stay_red(tmp_path):
    """7 个真失败 + 一行带 marker 的 pdf skip ⇒ red，不是 ⛔。"""
    statuses = {"pdf": "skip"}
    statuses.update({outp: "fail" for outp in _REAL_FAILURES})
    cell, cell_dir = _write_cell(
        tmp_path, markers=["pdflatex"], matrix=_matrix(statuses), assert_passed=False
    )

    state, reason = judge.judge_cell(cell, cell_dir)

    assert state == "red"
    assert "matrix" in reason
    assert "failed" in reason


def test_marker_without_declared_outputs_is_not_enough(tmp_path):
    """marker 命中但没配 env_missing_outputs ⇒ 不降级（fail-closed）。"""
    cell, cell_dir = _write_cell(
        tmp_path,
        markers=["pdflatex"],
        matrix=_matrix({outp: "fail" for outp in _REAL_FAILURES}),
        only_outputs=None,
        assert_passed=False,
    )

    state, _ = judge.judge_cell(cell, cell_dir)

    assert state == "red"


def test_unreadable_matrix_is_fail_closed(tmp_path):
    """marker 命中但 matrix 读不到 ⇒ 视为有失败，red。"""
    cell, cell_dir = _write_cell(tmp_path, markers=["pdflatex"], matrix=None)

    state, reason = judge.judge_cell(cell, cell_dir)

    assert state == "red"
    assert "读不到" in reason
