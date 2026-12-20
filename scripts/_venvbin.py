#!/usr/bin/env python3
"""Shared resolver for venv entry points (POSIX ``bin/`` vs Windows ``Scripts/``).

Why: the check_* helpers used to hardcode ``<repo>/.venv/bin/<name>``. That is a
POSIX-only layout: Windows venvs put the entry points under ``Scripts/`` with an
``.exe`` suffix, and the member packages (ol/opp/orf) may be installed into the
e2e repo's own ``.venv_win`` (built by ``scripts/setup_dev.ps1``).
The POSIX candidate order is unchanged, so Linux readouts stay byte-identical.
"""

from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
E2E_ROOT = HERE.parent


def posix_candidates(repo: Path, name: str) -> list[Path]:
    return [repo / ".venv" / "bin" / name, repo / "venv" / "bin" / name, repo / "bin" / name]


def windows_candidates(repo: Path, name: str) -> list[Path]:
    scripts = repo / ".venv_win" / "Scripts"
    return [
        scripts / f"{name}.exe",
        repo / ".venv" / "Scripts" / f"{name}.exe",
        E2E_ROOT / ".venv_win" / "Scripts" / f"{name}.exe",
    ]


def candidates(repo: Path, name: str) -> list[Path]:
    return windows_candidates(repo, name) if os.name == "nt" else posix_candidates(repo, name)


def resolve_bin(repo: Path, name: str) -> Path | None:
    for path in candidates(repo, name):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def apply_isolated_home(env: dict[str, str], home: str | Path) -> dict[str, str]:
    """Point a child-process env at an isolated home directory.

    Windows' Python resolves ``Path.home()`` / ``expanduser("~")`` from
    USERPROFILE (HOME is ignored), and writes temp files under TEMP/TMP.
    Setting HOME alone therefore lets the child escape the isolated home and
    write into the ancestor's real profile (am-L5 lost its DEMO.md marker
    this way). On POSIX only HOME is touched, so the readout is unchanged.
    """
    env["HOME"] = str(home)
    if os.name == "nt":
        env["USERPROFILE"] = str(home)
        tmp = Path(home) / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = str(tmp)
        env["TMP"] = str(tmp)
    return env
