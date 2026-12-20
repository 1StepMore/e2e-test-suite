"""Unit tests for the shared venv entry-point resolver and WORKSPACE defaults (#561).

The check_* helpers hardcoded ``/mnt/d/...`` as the workspace fallback and
``<repo>/.venv/bin/<name>`` for entry points. Both are POSIX-only layouts:
Windows venvs use ``Scripts/`` with ``.exe`` entry points, and the member
packages may live in the e2e repo's own ``.venv_win``. The POSIX behavior must
stay byte-identical, so both branches are pinned here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(module_name: str):
    path = SCRIPTS / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(f"_t_{module_name}", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


venvbin = _load("_venvbin")


class _FakeOS:
    """os proxy with a forced ``name``; everything else delegates to the real os."""

    def __init__(self, name: str):
        self.name = name

    def __getattr__(self, attr):
        return getattr(os, attr)


# ─────────────────────── WORKSPACE default ───────────────────────
def test_workspace_derives_from_hermes_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("E2E_WORKSPACE", raising=False)
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path))
    mod = _load("check_ol_translate")
    assert mod.WORKSPACE == tmp_path / "01-Projects"


def test_e2e_workspace_wins_over_hermes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path / "hermes"))
    monkeypatch.setenv("E2E_WORKSPACE", str(tmp_path / "explicit"))
    mod = _load("check_ol_translate")
    assert mod.WORKSPACE == tmp_path / "explicit"


def test_workspace_default_unchanged_without_env(monkeypatch):
    monkeypatch.delenv("E2E_WORKSPACE", raising=False)
    monkeypatch.delenv("HERMES_WORKSPACE", raising=False)
    mod = _load("check_ol_translate")
    assert mod.WORKSPACE == Path("/mnt/d/Hermes-Workspace/01-Projects")


def test_ai_upgrade_sentinel_workspace_derives_from_hermes_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("E2E_WORKSPACE", raising=False)
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path))
    mod = _load("check_ai_upgrade_sentinel")
    assert mod.WORKSPACE == tmp_path / "01-Projects"


def test_ai_upgrade_sentinel_e2e_workspace_wins_over_hermes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_WORKSPACE", str(tmp_path / "hermes"))
    monkeypatch.setenv("E2E_WORKSPACE", str(tmp_path / "explicit"))
    mod = _load("check_ai_upgrade_sentinel")
    assert mod.WORKSPACE == tmp_path / "explicit"


def test_ai_upgrade_sentinel_missing_names_repo_and_uv_separately(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("E2E_WORKSPACE", str(tmp_path / "empty-ws"))
    mod = _load("check_ai_upgrade_sentinel")
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(sys, "argv", ["check_ai_upgrade_sentinel.py", "--json"])

    assert mod.main() == 127
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "ok": False,
        "missing": ["AutoInfo repo", "uv"],
        "workspace": str(tmp_path / "empty-ws"),
    }


def test_ai_upgrade_sentinel_missing_uv_only(tmp_path, monkeypatch, capsys):
    ws = tmp_path / "ws"
    repo = ws / "AutoInfo"
    repo.mkdir(parents=True)
    (repo / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv("E2E_WORKSPACE", str(ws))
    mod = _load("check_ai_upgrade_sentinel")
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(sys, "argv", ["check_ai_upgrade_sentinel.py", "--json"])

    assert mod.main() == 127
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": False, "missing": ["uv"], "workspace": str(ws)}


# ─────────────────────── resolve_bin: POSIX ───────────────────────
def test_posix_candidate_order_and_executable_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(venvbin, "os", _FakeOS("posix"))
    repo = tmp_path / "repo"
    for rel in (".venv/bin/ol", "venv/bin/ol", "bin/ol"):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")
        p.chmod(0o755)

    assert venvbin.resolve_bin(repo, "ol") == repo / ".venv/bin/ol"
    (repo / ".venv/bin/ol").unlink()
    assert venvbin.resolve_bin(repo, "ol") == repo / "venv/bin/ol"
    (repo / "venv/bin/ol").unlink()
    assert venvbin.resolve_bin(repo, "ol") == repo / "bin/ol"

    # 非可执行文件不算入口（原脚本的 os.access(X_OK) 语义不变）
    (repo / "bin/ol").chmod(0o644)
    assert venvbin.resolve_bin(repo, "ol") is None


# ─────────────────────── resolve_bin: Windows ───────────────────────
def test_windows_candidate_order(tmp_path, monkeypatch):
    monkeypatch.setattr(venvbin, "os", _FakeOS("nt"))
    repo = tmp_path / "Omni_Localizer"
    e2e = tmp_path / "e2e-test-suite"
    monkeypatch.setattr(venvbin, "E2E_ROOT", e2e)

    assert venvbin.candidates(repo, "ol") == [
        repo / ".venv_win/Scripts/ol.exe",
        repo / ".venv/Scripts/ol.exe",
        e2e / ".venv_win/Scripts/ol.exe",
    ]
    assert venvbin.resolve_bin(repo, "ol") is None

    # 仓内 .venv_win 优先
    first = repo / ".venv_win/Scripts/ol.exe"
    first.parent.mkdir(parents=True)
    first.write_text("", encoding="utf-8")
    first.chmod(0o755)
    assert venvbin.resolve_bin(repo, "ol") == first

    # 仓内都没有 ⇒ 最后回落到 e2e 的 .venv_win（setup_dev.ps1 把成员包装在这里）
    third = e2e / ".venv_win/Scripts/opp.exe"
    third.parent.mkdir(parents=True)
    third.write_text("", encoding="utf-8")
    third.chmod(0o755)
    assert venvbin.resolve_bin(repo, "opp") == third


# ───────────────── demo_readiness.run_cmd: Windows system env (#563) ─────────────────
def _load_demo_readiness():
    path = SCRIPTS / "demo_readiness.py"
    spec = importlib.util.spec_from_file_location("_t_demo_readiness", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_run_cmd_isolated_env_on_windows_keeps_system_vars(tmp_path, monkeypatch):
    from types import SimpleNamespace

    dr = _load_demo_readiness()
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dr.subprocess, "run", fake_run)
    monkeypatch.setattr(dr.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    monkeypatch.setenv("SOME_API_KEY", "must-not-leak")
    monkeypatch.setattr(dr, "os", SimpleNamespace(name="nt", environ=os.environ))

    r = dr.run_cmd([str(tmp_path / "ol.exe"), "doctor"], tmp_path, 5, env_isolate=True)
    assert r["rc"] == 0
    env = captured["env"]
    # WinError 10106 的根因：缺 SystemRoot/windir 时子进程 import asyncio 就崩
    assert env["SystemRoot"] == r"C:\Windows"
    assert env["COMSPEC"] == r"C:\Windows\system32\cmd.exe"
    # 隔离语义不变：本机 *_API_KEY 仍不许漏进来
    assert "SOME_API_KEY" not in env


def test_run_cmd_isolated_env_on_posix_ignores_windows_system_vars(tmp_path, monkeypatch):
    from types import SimpleNamespace

    dr = _load_demo_readiness()
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dr.subprocess, "run", fake_run)
    monkeypatch.setattr(dr.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(dr, "os", SimpleNamespace(name="posix", environ=os.environ))

    dr.run_cmd(["ol", "doctor"], tmp_path, 5, env_isolate=True)
    assert "SystemRoot" not in captured["env"]


# ─────────────────── check_* scripts: shared resolver wiring (#564) ───────────────────
RESOLVER_SITES = {
    "check_ai_artifacts": ['venv_py = resolve_bin(repo, "python")'],
    "check_am_scenarios": [
        'venv_py = resolve_bin(repo, "python")',
        'bin_path = resolve_bin(repo, "automedia")',
    ],
    "check_ai_enduser_commands": ['DEFAULT_BIN = resolve_bin(DEFAULT_AI, "autoinfo")'],
    "check_ai_discoverability": ['AI_PY = resolve_bin(AI, "python")'],
}

HARDCODED_VENV_BIN = {
    "check_ai_artifacts": 'venv_py = repo / ".venv" / "bin" / "python"',
    "check_am_scenarios": 'venv_py = repo / ".venv" / "bin" / "python"',
    "check_ai_enduser_commands": 'DEFAULT_BIN = DEFAULT_AI / ".venv" / "bin" / "autoinfo"',
    "check_ai_discoverability": 'AI_PY = AI / ".venv" / "bin" / "python"',
}


def test_check_scripts_wire_shared_resolver():
    import re

    for name, sites in RESOLVER_SITES.items():
        src = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        assert re.search(r"^from _venvbin import .*\bresolve_bin\b", src, re.M), name
        for site in sites:
            assert site in src, f"{name}: {site!r} not wired"
        assert HARDCODED_VENV_BIN[name] not in src, f"{name}: hardcoded .venv/bin assignment left"


def test_check_script_module_constants_come_from_resolver(tmp_path, monkeypatch):
    import _venvbin  # the name the check_* scripts actually import from

    sentinel = tmp_path / "Scripts" / "entry.exe"
    monkeypatch.setattr(_venvbin, "resolve_bin", lambda repo, name: sentinel)
    assert _load("check_ai_enduser_commands").DEFAULT_BIN == sentinel
    assert _load("check_ai_discoverability").AI_PY == sentinel


# ────────────── check_* scripts: isolated home env on Windows (#566) ──────────────
def _load_with_nt_venvbin(module_name: str, monkeypatch):
    """Load a check_* module while ``_venvbin`` thinks it is on Windows.

    Patch only the ``_venvbin`` module's ``os``: changing the global
    ``os.name`` would make pathlib build WindowsPath objects on POSIX.
    """
    import _venvbin

    monkeypatch.setattr(_venvbin, "os", _FakeOS("nt"))
    return _load(module_name)


def _assert_windows_isolated_home(env: dict, home: Path) -> None:
    assert env["HOME"] == str(home)
    assert env["USERPROFILE"] == str(home)
    assert env["TEMP"] == str(home / "tmp")
    assert env["TMP"] == str(home / "tmp")
    assert (home / "tmp").is_dir()


def test_apply_isolated_home_posix_only_sets_home(tmp_path, monkeypatch):
    monkeypatch.setattr(venvbin, "os", _FakeOS("posix"))
    home = tmp_path / "home"
    env = {"KEEP": "1"}
    assert venvbin.apply_isolated_home(env, home) == {
        "KEEP": "1",
        "HOME": str(home),
    }
    assert not (home / "tmp").exists()


def test_apply_isolated_home_accepts_str_and_path(tmp_path, monkeypatch):
    monkeypatch.setattr(venvbin, "os", _FakeOS("nt"))
    home = tmp_path / "home"
    # 两个调用点传的类型不同（str / Path）：签名不逼调用方转换。
    assert venvbin.apply_isolated_home({}, str(home))["USERPROFILE"] == str(home)
    assert venvbin.apply_isolated_home({}, home)["USERPROFILE"] == str(home)


def test_am_partial_artifact_isolated_home_on_windows(tmp_path, monkeypatch):
    from types import SimpleNamespace

    mod = _load_with_nt_venvbin("check_am_partial_artifact", monkeypatch)
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    home = tmp_path / "home"
    home.mkdir()

    mod._run_demo(tmp_path / "python", tmp_path, "text_with_cover", home, timeout=5)
    _assert_windows_isolated_home(captured["env"], home)


def test_ai_enduser_commands_isolated_home_on_windows(tmp_path, monkeypatch):
    mod = _load_with_nt_venvbin("check_ai_enduser_commands", monkeypatch)
    work_root = tmp_path / "work"

    _proj, env, _logs, err = mod.prepare_project(
        tmp_path / "autoinfo", [], {}, 5, work_root
    )
    assert err is None
    _assert_windows_isolated_home(env, work_root / "home")


def test_ai_upgrade_sentinel_isolated_home_on_windows(tmp_path, monkeypatch):
    mod = _load_with_nt_venvbin("check_ai_upgrade_sentinel", monkeypatch)
    home = tmp_path / "home"

    _assert_windows_isolated_home(mod._clean_env(home=home), home)


def test_opp_wheel_config_isolated_home_on_windows(tmp_path, monkeypatch):
    mod = _load_with_nt_venvbin("check_opp_wheel_config", monkeypatch)
    home = tmp_path / "home"

    _assert_windows_isolated_home(mod._clean_env(home=home), home)


def test_check_scripts_use_isolated_home_helper():
    for name in (
        "check_am_partial_artifact",
        "check_ai_enduser_commands",
        "check_ai_upgrade_sentinel",
        "check_opp_wheel_config",
    ):
        src = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        assert "apply_isolated_home" in src, name
        assert 'env["HOME"] = ' not in src, f"{name}: HOME still set by hand"


# ────── check_am_scenarios.parse_subcommands: both box styles (#567) ──────
def test_parse_subcommands_accepts_modern_and_legacy_box_corners():
    mod = _load("check_am_scenarios")
    modern = """
╭─ Commands ─────────────────╮
│ run       Run a scenario.  │
│ account   Manage account.  │
╰────────────────────────────╯
"""
    legacy = """
┌─ Commands ─────────────────┐
│ run       Run a scenario.  │
└────────────────────────────┘
"""
    assert mod.parse_subcommands(modern) == {"run", "account"}
    assert mod.parse_subcommands(legacy) == {"run"}


def test_parse_subcommands_ignores_non_commands_legacy_box():
    mod = _load("check_am_scenarios")
    text = """
┌─ Commands ─────────────────┐
│ run       Run a scenario.  │
└────────────────────────────┘
┌─ Options ──────────────────┐
│ --help    Show this.       │
│ version   Show version.    │
└────────────────────────────┘
"""
    assert mod.parse_subcommands(text) == {"run"}


# ────────── check_ai_upgrade_sentinel: fresh-venv entry points (#573) ──────────
def test_ai_upgrade_sentinel_venv_entrypoints_posix(tmp_path):
    mod = _load("check_ai_upgrade_sentinel")
    venv = tmp_path / "venv"
    assert mod._venv_entrypoints(venv, nt=False) == (
        venv / "bin" / "python",
        venv / "bin" / "autoinfo",
    )


def test_ai_upgrade_sentinel_venv_entrypoints_windows(tmp_path):
    mod = _load("check_ai_upgrade_sentinel")
    venv = tmp_path / "venv"
    assert mod._venv_entrypoints(venv, nt=True) == (
        venv / "Scripts" / "python.exe",
        venv / "Scripts" / "autoinfo.exe",
    )


def test_ai_upgrade_sentinel_venv_entrypoints_default_follows_host(tmp_path):
    mod = _load("check_ai_upgrade_sentinel")
    venv = tmp_path / "venv"
    assert mod._venv_entrypoints(venv) == mod._venv_entrypoints(
        venv, nt=(os.name == "nt")
    )
