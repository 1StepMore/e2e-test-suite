"""Unit tests for the demo_readiness readout envelope (E2).

The seventh face's cells carry a pseudo repo name (跨仓链) that is not a real
checkout. It stays visible in ``repo_states``, but it must not poison the
envelope: a full-marks run was permanently UNVERIFIED with the single reason
``跨仓链: 仓不在`` while all five real repos sat on remote main.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_readiness.py"
_spec = importlib.util.spec_from_file_location("demo_readiness", _SCRIPT)
demo_readiness = importlib.util.module_from_spec(_spec)
sys.modules["demo_readiness"] = demo_readiness
_spec.loader.exec_module(demo_readiness)

REAL_REPOS = (
    "AutoInfo",
    "AutoMedia",
    "Omni_Pre_Processor",
    "Omni_Localizer",
    "Omni_Re_Formatter",
)
PSEUDO = "跨仓链"


def _state(repo: str, **overrides) -> dict:
    st = {
        "repo": repo,
        "present": True,
        "dirty": False,
        "sha": "abc1234",
        "remote_main": "abc1234" + "0" * 33,
        "on_remote_main": True,
    }
    st.update(overrides)
    return st


def _full_board() -> list[dict]:
    # 伪仓照常出现在读数里（present=false），只是不参与判定
    return [_state(r) for r in REAL_REPOS] + [{"repo": PSEUDO, "present": False}]


def test_pseudo_repo_is_known():
    assert PSEUDO in demo_readiness.PSEUDO_REPOS


def test_full_board_with_pseudo_repo_has_no_reasons():
    assert demo_readiness._verify_reasons(_full_board()) == []


def test_pseudo_repo_is_skipped_even_with_other_flags():
    states = [_state(r) for r in REAL_REPOS] + [
        {"repo": PSEUDO, "present": False, "dirty": True}
    ]
    assert demo_readiness._verify_reasons(states) == []


def test_real_repo_missing_is_still_a_reason():
    states = _full_board()
    states[0] = _state(REAL_REPOS[0], present=False)
    assert f"{REAL_REPOS[0]}: 仓不在" in demo_readiness._verify_reasons(states)


def test_real_repo_dirty_is_still_a_reason():
    states = _full_board()
    states[1] = _state(REAL_REPOS[1], dirty=True)
    assert f"{REAL_REPOS[1]}: 工作树脏" in demo_readiness._verify_reasons(states)


def test_real_repo_off_remote_main_is_still_a_reason():
    states = _full_board()
    states[2] = _state(REAL_REPOS[2], sha="deadbee", on_remote_main=False)
    reasons = demo_readiness._verify_reasons(states)
    assert any(r.startswith(f"{REAL_REPOS[2]}: 被测 deadbee != 远端 main") for r in reasons)


def test_real_repo_without_remote_main_is_still_a_reason():
    states = _full_board()
    states[3] = _state(REAL_REPOS[3], remote_main="", on_remote_main=False)
    assert f"{REAL_REPOS[3]}: 拿不到远端 main" in demo_readiness._verify_reasons(states)


# ─────────────────── HERMES_WORKSPACE default derivation (#583) ───────────────────
def test_workspace_default_honors_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path / "explicit"))
    assert demo_readiness.default_workspace() == tmp_path / "explicit"


def test_workspace_default_derives_from_script_location(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_WORKSPACE", raising=False)
    ws = tmp_path / "Hermes-Workspace"
    (ws / "01-Projects" / "e2e-test-suite" / "scripts").mkdir(parents=True)
    script = ws / "01-Projects" / "e2e-test-suite" / "scripts" / "demo_readiness.py"
    script.write_text("", encoding="utf-8")
    assert demo_readiness.default_workspace(script) == ws


def test_workspace_default_falls_back_to_wsl_path(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_WORKSPACE", raising=False)
    script = tmp_path / "a" / "b" / "c" / "demo_readiness.py"
    script.parent.mkdir(parents=True)
    script.write_text("", encoding="utf-8")
    assert demo_readiness.default_workspace(script) == Path("/mnt/d/Hermes-Workspace")


# ─────────────────── readiness_isolated envelope gating (#583) ───────────────────
_RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "readiness_isolated.py"
_rspec = importlib.util.spec_from_file_location("readiness_isolated", _RUNNER)
readiness_isolated = importlib.util.module_from_spec(_rspec)
sys.modules["readiness_isolated"] = readiness_isolated
_rspec.loader.exec_module(readiness_isolated)


def _summary(verified: bool, red: int) -> dict:
    return {
        "envelope": {"verified": verified, "verdict": "VERIFIED" if verified else "UNVERIFIED"},
        "counts": {"green": 34 - red, "red": red, "blocked": 0, "todo": 0},
    }


def test_envelope_ok_requires_verified_and_zero_red():
    assert readiness_isolated.envelope_ok(_summary(True, 0)) is True
    assert readiness_isolated.envelope_ok(_summary(False, 0)) is False
    assert readiness_isolated.envelope_ok(_summary(True, 1)) is False
    assert readiness_isolated.envelope_ok(_summary(False, 1)) is False


def test_runner_workspace_default_matches_demo_readiness(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path / "explicit"))
    assert readiness_isolated.default_source_workspace() == tmp_path / "explicit"

    monkeypatch.delenv("HERMES_WORKSPACE", raising=False)
    ws = tmp_path / "Hermes-Workspace"
    (ws / "01-Projects" / "e2e-test-suite" / "scripts").mkdir(parents=True)
    script = ws / "01-Projects" / "e2e-test-suite" / "scripts" / "readiness_isolated.py"
    script.write_text("", encoding="utf-8")
    assert readiness_isolated.default_source_workspace(script) == ws


# ─────────────────── isolated HOME AutoInfo fixture (#591) ───────────────────
def test_render_fixture_expands_env_default(monkeypatch):
    monkeypatch.delenv("AUTOINFO_FIXTURE_BASE_URL", raising=False)
    text = readiness_isolated.render_fixture(
        "base_url: ${AUTOINFO_FIXTURE_BASE_URL:-http://127.0.0.1:8787/v1}\n"
    )
    assert "base_url: http://127.0.0.1:8787/v1" in text

    monkeypatch.setenv("AUTOINFO_FIXTURE_BASE_URL", "http://127.0.0.1:9/v1")
    text = readiness_isolated.render_fixture(
        "base_url: ${AUTOINFO_FIXTURE_BASE_URL:-http://127.0.0.1:8787/v1}\n"
    )
    assert "base_url: http://127.0.0.1:9/v1" in text


def test_prepare_isolated_home_seeds_fixture_without_overwrite(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOINFO_FIXTURE_BASE_URL", raising=False)
    home = readiness_isolated.prepare_isolated_home(tmp_path)
    cfg = home / ".autoinfo" / "config.yaml"
    assert cfg.is_file()
    body = cfg.read_text(encoding="utf-8")
    assert "api_key: fixture-not-a-secret" in body
    assert "base_url: http://127.0.0.1:8787/v1" in body

    cfg.write_text("custom: kept\n", encoding="utf-8")
    readiness_isolated.prepare_isolated_home(tmp_path)
    assert cfg.read_text(encoding="utf-8") == "custom: kept\n"


def test_prepare_ai_project_config_seeds_placeholder_key(tmp_path):
    proj = tmp_path / "01-Projects"
    (proj / "AutoInfo").mkdir(parents=True)
    cfg = readiness_isolated.prepare_ai_project_config(proj)
    body = cfg.read_text(encoding="utf-8")
    assert "api_key: ${AUTOINFO_LLM_API_KEY}" in body
    assert "base_url: http://127.0.0.1:8787/v1" in body
    assert "real" not in body.lower()

    cfg.write_text("custom: kept\n", encoding="utf-8")
    readiness_isolated.prepare_ai_project_config(proj)
    assert cfg.read_text(encoding="utf-8") == "custom: kept\n"
    assert ".autoinfo" not in readiness_isolated._ENV_CARRY


def test_seed_ai_kb_writes_fresh_fixture_entries(tmp_path):
    proj = tmp_path / "01-Projects"
    (proj / "AutoInfo").mkdir(parents=True)
    written = readiness_isolated.seed_ai_kb(proj, day="2027-01-01")
    assert written >= 1
    entries = list((proj / "AutoInfo" / "knowledge" / "medical-research").rglob("*.md"))
    assert len(entries) == written
    body = entries[0].read_text(encoding="utf-8")
    assert 'collected_at: "2027-01-01"' in body
    assert "__FIXTURE_DATE__" not in body

    assert readiness_isolated.seed_ai_kb(proj, day="2027-02-02") == 0
