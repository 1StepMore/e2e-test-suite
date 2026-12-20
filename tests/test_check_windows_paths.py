"""Unit tests for the shared venv entry-point resolver and WORKSPACE defaults (#561).

The check_* helpers hardcoded ``/mnt/d/...`` as the workspace fallback and
``<repo>/.venv/bin/<name>`` for entry points. Both are POSIX-only layouts:
Windows venvs use ``Scripts/`` with ``.exe`` entry points, and the member
packages may live in the e2e repo's own ``.venv_win``. The POSIX behavior must
stay byte-identical, so both branches are pinned here.
"""

from __future__ import annotations

import importlib.util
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
