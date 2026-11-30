"""Tests for scripts/publish_governance_evidence.py (issue #475).

The gate's LOW-RISK verdict is only useful if it is *visible*: the workflow
posts it as a PR comment so "auto-allowed" never looks like "nobody looked".
These tests pin the comment body and the no-op path without touching `gh`.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "publish_governance_evidence.py"
)

_spec = importlib.util.spec_from_file_location("governance_evidence", SCRIPT)
evidence = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(evidence)

LOW_RISK = {
    "level": "low-risk",
    "base_ref": "origin/main",
    "files": [{"path": ".github/workflows/ci.yml", "changed_lines": 4}],
    "judged": ["R1 no job removed or renamed", "R5 no fake-green shape introduced"],
}


def test_body_is_reproducible_and_marked() -> None:
    body = evidence._body(LOW_RISK)
    assert evidence.MARKER in body
    assert "origin/main" in body
    assert "`.github/workflows/ci.yml`" in body
    assert "| 改动行数 | 4 |" in body
    assert "R1 no job removed or renamed" in body
    # The escape hatch must be stated, otherwise the block reads as final.
    assert "governance-approved" in body


def test_main_is_a_noop_unless_low_risk(tmp_path: Path, monkeypatch, capsys) -> None:
    verdict = tmp_path / "verdict.json"
    verdict.write_text(json.dumps({"level": "red", "reasons": ["R8: gate"]}), "utf-8")
    calls: list[tuple] = []
    monkeypatch.setattr(evidence, "_gh", lambda *args, **kwargs: calls.append(args) or "")

    code = evidence.main(
        ["--verdict", str(verdict), "--repo", "o/r", "--pr", "1"]
    )

    assert code == 0
    assert calls == []
    assert "no comment" in capsys.readouterr().out


def test_main_updates_the_existing_comment(tmp_path: Path, monkeypatch) -> None:
    verdict = tmp_path / "verdict.json"
    verdict.write_text(json.dumps(LOW_RISK), "utf-8")
    calls: list[tuple] = []

    def fake_gh(*args: str, **kwargs) -> str:
        calls.append(args)
        return "12345" if args[0] == "api" and "--jq" in args else ""

    monkeypatch.setattr(evidence, "_gh", fake_gh)

    code = evidence.main(["--verdict", str(verdict), "--repo", "o/r", "--pr", "7"])

    assert code == 0
    assert calls[0][:2] == ("api", "repos/o/r/issues/7/comments")
    assert calls[1][:3] == ("api", "repos/o/r/issues/comments/12345", "-X")
    assert calls[1][3] == "PATCH"
