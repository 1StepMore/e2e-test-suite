"""Unit tests for demo_readiness Windows compatibility (#557).

Windows venvs live in ``.venv_win/Scripts`` with ``.exe`` entry points, not in
``.venv/bin``. The POSIX branch must stay byte-identical (the 34-cell readout
depends on it), so both branches are pinned here.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_readiness.py"
_spec = importlib.util.spec_from_file_location("demo_readiness", _SCRIPT)
demo_readiness = importlib.util.module_from_spec(_spec)
sys.modules["demo_readiness"] = demo_readiness
_spec.loader.exec_module(demo_readiness)


def _norm(p: Path) -> str:
    return str(p).replace("\\", "/")


def _workspace(tmp_path, monkeypatch) -> Path:
    proj = tmp_path / "01-Projects"
    proj.mkdir()
    monkeypatch.setattr(demo_readiness, "PROJ", proj)
    return proj


# ─────────────────────────── bin_of / py_of ───────────────────────────
def test_posix_bin_and_py_keep_venv_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_readiness, "PROJ", tmp_path)
    monkeypatch.setattr(os, "name", "posix")
    assert demo_readiness.bin_of("Omni_Localizer", "ol") == tmp_path / "Omni_Localizer/.venv/bin/ol"
    assert demo_readiness.py_of("Omni_Localizer") == tmp_path / "Omni_Localizer/.venv/bin/python"


def test_windows_bin_and_py_prefer_repo_venv_win_exe(tmp_path, monkeypatch):
    _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "name", "nt")
    # 什么都不存在 ⇒ 返回第一候选（.exe），报错 detail 才指向实际找的路径
    assert _norm(demo_readiness.bin_of("Omni_Localizer", "ol")).endswith(
        ".venv_win/Scripts/ol.exe"
    )
    assert _norm(demo_readiness.py_of("Omni_Localizer")).endswith(
        ".venv_win/Scripts/python.exe"
    )


def test_windows_bin_candidate_order(tmp_path, monkeypatch):
    proj = _workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "name", "nt")
    scripts = proj / "Omni_Localizer" / ".venv_win" / "Scripts"
    e2e_scripts = proj / "e2e-test-suite" / ".venv_win" / "Scripts"

    # 2) 无 .exe 后缀的兜底
    scripts.mkdir(parents=True)
    (scripts / "ol").write_text("", encoding="utf-8")
    assert demo_readiness.bin_of("Omni_Localizer", "ol") == scripts / "ol"

    # 1) 仓内 .exe 优先于无后缀文件
    (scripts / "ol.exe").write_text("", encoding="utf-8")
    assert demo_readiness.bin_of("Omni_Localizer", "ol") == scripts / "ol.exe"

    # 3) 仓内都没有 ⇒ 用 e2e 的 .venv_win（setup_dev.ps1 建的那个）
    other = "Omni_Pre_Processor"
    e2e_scripts.mkdir(parents=True)
    (e2e_scripts / "opp.exe").write_text("", encoding="utf-8")
    assert demo_readiness.bin_of(other, "opp") == e2e_scripts / "opp.exe"


# ─────────────────────────── repo_state dirty ───────────────────────────
def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_repo_state_ignores_venv_dirs(tmp_path, monkeypatch):
    proj = tmp_path / "01-Projects"
    repo = proj / "FakeRepo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "tracked.txt").write_text("x", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(demo_readiness, "PROJ", proj)

    for venv in (".venv", ".venv_win", ".venv_ol"):
        d = repo / venv / "Scripts"
        d.mkdir(parents=True)
        (d / "x").write_text("bin", encoding="utf-8")
    assert demo_readiness.repo_state("FakeRepo")["dirty"] is False

    # 对照组：普通未跟踪文件仍然算脏（别把 exclude 放宽成整棵树）
    (repo / "untracked.txt").write_text("y", encoding="utf-8")
    assert demo_readiness.repo_state("FakeRepo")["dirty"] is True


# ─────────────────────────── run_cmd 隔离环境 ───────────────────────────
def _capture_run_cmd_env(monkeypatch, tmp_path, **kwargs) -> dict:
    captured: dict = {}

    def fake_run(argv, **run_kwargs):
        captured.update(run_kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(demo_readiness.subprocess, "run", fake_run)
    r = demo_readiness.run_cmd([str(tmp_path / "x")], tmp_path, 5, **kwargs)
    assert r["rc"] == 0
    return captured["env"]


def test_run_cmd_default_does_not_inject_llm_engine(tmp_path, monkeypatch):
    for key in demo_readiness.LLM_ENGINE_VARS:
        monkeypatch.setenv(key, "llm")  # host shell value must not leak into default form
    env = _capture_run_cmd_env(monkeypatch, tmp_path)
    assert not [k for k in demo_readiness.LLM_ENGINE_VARS if k in env]


def test_run_cmd_pin_llm_sets_all_three_engine_vars(tmp_path, monkeypatch):
    for key in demo_readiness.LLM_ENGINE_VARS:
        monkeypatch.delenv(key, raising=False)
    env = _capture_run_cmd_env(monkeypatch, tmp_path, engine="llm")
    assert [env[k] for k in demo_readiness.LLM_ENGINE_VARS] == ["llm", "llm", "llm"]


def test_cells_engine_groups_cover_34():
    all_cells = demo_readiness.cells()
    assert len(all_cells) == 34
    assert all(c.engine in (demo_readiness.ENGINE_AGENT, demo_readiness.ENGINE_PIN_LLM) for c in all_cells)
    pin = {c.id for c in all_cells if c.engine == demo_readiness.ENGINE_PIN_LLM}
    agent = {c.id for c in all_cells if c.engine == demo_readiness.ENGINE_AGENT}
    assert pin == {"ai-L4", "ol-L3"}
    assert len(agent) == 32 and len(pin) == 2 and not (agent & pin)
    assert {c.id for c in all_cells} == agent | pin


def test_run_cmd_isolated_env_on_windows_sets_userprofile_and_temp(tmp_path, monkeypatch):
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(demo_readiness.subprocess, "run", fake_run)
    monkeypatch.setattr(demo_readiness.tempfile, "gettempdir", lambda: str(tmp_path))
    # 只替换本模块看到的 os：直接改全局 os.name 会让 pathlib 在 POSIX 上
    # 按 os.name 去造 WindowsPath（3.13 在实例化时分派）。
    monkeypatch.setattr(
        demo_readiness, "os", SimpleNamespace(name="nt", environ=os.environ)
    )

    r = demo_readiness.run_cmd([str(tmp_path / "ol.exe"), "doctor"], tmp_path, 5, env_isolate=True)
    assert r["rc"] == 0

    home = tmp_path / "omni-isolated-home"
    env = captured["env"]
    assert env["HOME"] == str(home)
    assert env["USERPROFILE"] == str(home)
    assert env["TEMP"] == str(home / "tmp")
    assert env["TMP"] == str(home / "tmp")
    # 「零凭据」语义不变：任何 *_API_KEY 都不许进隔离环境
    assert not [k for k in env if k.endswith("_API_KEY")]


# ──────────────────── opp-L2 output-unwritable fixture (#568) ────────────────────
def test_opp_unwritable_dir_posix_keeps_proc_nope(monkeypatch):
    monkeypatch.setattr(
        demo_readiness, "os", SimpleNamespace(name="posix", environ=os.environ)
    )
    assert demo_readiness._opp_unwritable_dir() == "/proc/nope"


def test_opp_unwritable_dir_windows_uses_existing_file(tmp_path, monkeypatch):
    probe = tmp_path / "with_lists.docx"
    probe.write_text("x", encoding="utf-8")
    monkeypatch.setattr(demo_readiness, "_opp_probe_input", lambda: probe)
    monkeypatch.setattr(
        demo_readiness, "os", SimpleNamespace(name="nt", environ=os.environ)
    )

    # Windows 没有 /proc：用一个已存在的普通文件，OPP mkdir 必抛 FileExistsError。
    assert demo_readiness._opp_unwritable_dir() == str(probe)


def test_opp_l2_output_unwritable_argv_is_cross_platform(tmp_path, monkeypatch):
    probe = tmp_path / "with_lists.docx"
    probe.write_text("x", encoding="utf-8")
    monkeypatch.setattr(demo_readiness, "_opp_probe_input", lambda: probe)
    monkeypatch.setattr(demo_readiness, "PROJ", tmp_path)
    monkeypatch.setattr(
        demo_readiness, "os", SimpleNamespace(name="nt", environ=os.environ)
    )

    cell = next(c for c in demo_readiness.cells() if c.id == "opp-L2")
    assertion = next(a for a in cell.asserts if a.label == "output-unwritable")
    argv = assertion.spec["argv"]

    assert "/proc/nope" not in argv
    assert str(probe) in argv
    # 断言语义没动：仍要求 rc=1 + code + 无 traceback。
    assert assertion.spec["expect_rc"] == 1
    assert assertion.spec["must_contain"] == r"OPP_OUTPUT_UNWRITABLE"
    assert "Traceback" in assertion.spec["must_not_contain"]
