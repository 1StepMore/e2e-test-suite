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
