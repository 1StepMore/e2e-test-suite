#!/usr/bin/env python3
"""ai-L6 真断言：升级/回退可实跑，哨兵 0 新红（AutoInfo）。

背景：`ai-L6.sentinel-diff` 一直是 todo（"要跑升级前后两轮哨兵；S5 造"）。
这里做一个真能跑的版本：

  哨兵（sentinel）= 一组只读 AutoInfo CLI 命令（doctor / domain list / status / --help），
  在**空 HOME** 下跑，记每条是绿（rc=0，--json 能解析）还是红。
  升级前 = 装**上一个 release tag** 建出的 wheel（git describe --tags --abbrev=0）；
  升级   = 装当前 checkout 建出的 wheel（uv pip install -U）；
  回退   = 装回上一个 tag 的 wheel。

判据：
1. ``wheels_built``     —— 旧/新两个 wheel 都建出来了；
2. ``prev_runs``        —— 升级前哨兵跑完（至少 1 条绿，证明哨兵本身可用，不是全红）；
3. ``upgrade_no_new_red`` —— 升级后**没有**任何「升级前绿、升级后不绿」的命令（0 新红）；
4. ``rollback_ok``      —— 回退后哨兵绿集合与升级前一致（回退可实跑）。

退出码：0 全过；1 有红；127 环境缺失（找不到 AutoInfo 仓 / uv / 没有 git tag）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from _venvbin import apply_isolated_home

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(
    os.environ.get("E2E_WORKSPACE")
    or Path(os.environ.get("HERMES_WORKSPACE", "/mnt/d/Hermes-Workspace")) / "01-Projects"
)

SENTINEL = [
    ["--help"],
    ["doctor", "--json"],
    ["domain", "list", "--json"],
    ["status", "--json"],
]


def _repo(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_dir() else None
    for name in ("AutoInfo", "autoinfo"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _run(argv: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: int = 600) -> dict:
    try:
        r = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
        return {"rc": r.returncode, "out": (r.stdout or "") + (r.stderr or "")}
    except subprocess.TimeoutExpired:
        return {"rc": 124, "out": "TIMEOUT"}


def _venv_entrypoints(venv: Path, nt: bool | None = None) -> tuple[Path, Path]:
    """Resolve ``(python, autoinfo)`` inside a freshly created venv.

    ``uv venv`` follows the host layout: POSIX puts executables in ``bin/``,
    Windows in ``Scripts/`` with an ``.exe`` suffix. The POSIX result is
    exactly the historical ``venv/bin/python`` / ``venv/bin/autoinfo``.
    """
    if nt is None:
        nt = os.name == "nt"
    if nt:
        return venv / "Scripts" / "python.exe", venv / "Scripts" / "autoinfo.exe"
    return venv / "bin" / "python", venv / "bin" / "autoinfo"


def _clean_env(home: Path | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"}
    }
    if home is not None:
        apply_isolated_home(env, home)
    return env


def _sentinel(bin_path: Path, home: Path, cwd: Path) -> dict[str, bool]:
    """Run every sentinel command; green = rc 0 (+ parses as JSON for --json ones)."""
    res: dict[str, bool] = {}
    env = _clean_env(home=home)
    for argv in SENTINEL:
        key = " ".join(argv)
        r = _run([str(bin_path), *argv], cwd, env, timeout=180)
        ok = r["rc"] == 0
        if ok and "--json" in argv:
            try:
                json.loads(r["out"])
            except Exception:
                ok = False
        res[key] = ok
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--repo", default="")
    args = ap.parse_args()

    repo = _repo(args.repo)
    uv = shutil.which("uv")
    missing = []
    if repo is None:
        missing.append("AutoInfo repo")
    if not uv:
        missing.append("uv")
    if missing:
        print(
            json.dumps(
                {"ok": False, "missing": missing, "workspace": str(WORKSPACE)},
                ensure_ascii=False,
            )
        )
        return 127

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="ai-l6-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}
    detail: dict[str, object] = {}

    # previous release tag (the "upgrade from" version)
    rt = _run(["git", "-C", str(repo), "describe", "--tags", "--abbrev=0"], out_dir, timeout=60)
    prev_tag = rt["out"].strip().splitlines()[-1] if rt["rc"] == 0 and rt["out"].strip() else ""
    if not prev_tag:
        print(json.dumps({"ok": False, "missing": "no git tag in repo"}, ensure_ascii=False))
        return 127
    detail["prev_tag"] = prev_tag

    # build both wheels
    whl_old, whl_new = out_dir / "wheels" / "old", out_dir / "wheels" / "new"
    whl_old.mkdir(parents=True, exist_ok=True)
    whl_new.mkdir(parents=True, exist_ok=True)
    wt = out_dir / "wt-prev"
    _run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], out_dir, timeout=120)
    _run(["git", "-C", str(repo), "worktree", "prune"], out_dir, timeout=120)
    _run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), prev_tag], out_dir, timeout=180)
    b_old = _run([uv, "build", "--wheel", "--out-dir", str(whl_old), str(wt)], out_dir, timeout=600)
    b_new = _run([uv, "build", "--wheel", "--out-dir", str(whl_new), str(repo)], out_dir, timeout=600)
    _run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], out_dir, timeout=120)
    old_w = sorted(whl_old.glob("*.whl"))
    new_w = sorted(whl_new.glob("*.whl"))
    checks["wheels_built"] = bool(old_w) and bool(new_w)
    detail["old_wheel"] = str(old_w[0]) if old_w else ""
    detail["new_wheel"] = str(new_w[0]) if new_w else ""
    detail["build_tail"] = (b_old["out"] + b_new["out"])[-600:]
    if not checks["wheels_built"]:
        payload = {"ok": False, "checks": checks, "red": ["wheels_built"], "detail": detail}
        (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1

    # fresh venv + install the previous release
    venv = out_dir / "venv"
    if venv.exists():
        shutil.rmtree(venv)
    _run([uv, "venv", str(venv)], out_dir, timeout=300)
    vpy, vbin = _venv_entrypoints(venv)
    inst_old = _run([uv, "pip", "install", "--python", str(vpy), str(old_w[0])], out_dir, timeout=900)
    detail["install_old_rc"] = inst_old["rc"]
    home = out_dir / "home"
    home.mkdir(exist_ok=True)
    # cwd = the repo checkout: `doctor` / `domain list` expect a project config
    # in the working directory (an empty cwd makes doctor exit 1 on 1.38.9).
    cwd = repo

    before = _sentinel(vbin, home, cwd) if vbin.exists() else {}
    detail["before"] = before
    checks["prev_runs"] = bool(before) and any(before.values())

    # upgrade
    up = _run([uv, "pip", "install", "--python", str(vpy), "-U", str(new_w[0])], out_dir, timeout=900)
    detail["upgrade_rc"] = up["rc"]
    after = _sentinel(vbin, home, cwd) if vbin.exists() else {}
    detail["after"] = after
    new_red = [k for k, v in before.items() if v and not after.get(k, False)]
    detail["new_red"] = new_red
    checks["upgrade_no_new_red"] = up["rc"] == 0 and not new_red

    # rollback to the previous release
    rb = _run([uv, "pip", "install", "--python", str(vpy), str(old_w[0])], out_dir, timeout=900)
    detail["rollback_rc"] = rb["rc"]
    rolled = _sentinel(vbin, home, cwd) if vbin.exists() else {}
    detail["rolled_back"] = rolled
    checks["rollback_ok"] = rb["rc"] == 0 and rolled == before

    red = [k for k, v in checks.items() if not v]
    payload = {
        "schema": "ai-upgrade-sentinel/v1",
        "repo": str(repo),
        "prev_tag": prev_tag,
        "checks": checks,
        "red": red,
        "ok": not red,
        "detail": detail,
        "out_dir": str(out_dir),
    }
    (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
