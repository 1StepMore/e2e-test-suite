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
