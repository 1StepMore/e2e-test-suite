#!/usr/bin/env python3
"""am-L5 真断言：失败不留半成品（AutoMedia `automedia demo`）。

为什么要有这个脚本（而不是只 grep 测试文件名）：
am-L5 的旧断言是 `todo` —— AutoMedia 的 tests/ 里没有一个可指名的「失败不留半成品」用例。
2026-12-15 本机隔离 HOME 实测：`automedia demo --mode bogus_mode` 时流水线**失败**
（status=failed，项目目录里只有 00_project_info.json），但 CLI 仍打印绿色 `Demo complete.`、
在 projects 根写 `DEMO.md` 完成标记、并且 **exit 0** —— 「失败」对外长得像「成功」，
脚本/下游拿 exit code 判成败会把它当成产出了一个完整项目（AutoMedia#813）。

判据（每条都落在真跑 + 打开目录看产物）：

1. ``failed_run_nonzero``   —— 失败 run 的退出码 != 0（fail-closed）；
2. ``failed_run_no_complete`` —— 失败 run 的输出里**没有** `Demo complete` 文案；
3. ``failed_run_no_marker`` —— 失败 run 后 projects 目录（含子目录）里**没有** `DEMO.md` 完成标记；
4. ``ok_run_succeeds``      —— 对照组：有效 mode（text_with_cover）rc == 0；
5. ``ok_run_marker_in_project`` —— 对照组：`DEMO.md` 落在**项目目录内**（证明断言不是把成功路径也判死）。

退出码：0 全过；1 有红；127 环境缺失（找不到 AutoMedia 仓或 `.venv/bin/python`）——
由 demo_readiness 记 ⛔，不记红。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from _venvbin import apply_isolated_home, resolve_bin

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(
    os.environ.get("E2E_WORKSPACE")
    or Path(os.environ.get("HERMES_WORKSPACE", "/mnt/d/Hermes-Workspace")) / "01-Projects"
)


def _repo(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_dir() else None
    for name in ("AutoMedia-repo", "AutoMedia", "automedia"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _venv_python(repo: Path) -> Path | None:
    return resolve_bin(repo, "python")


def _run_demo(py: Path, repo: Path, mode: str, home: Path, timeout: int = 420) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"}
    }
    apply_isolated_home(env, home)
    argv = [str(py), "-m", "automedia", "demo", "--mode", mode]
    try:
        r = subprocess.run(
            argv, cwd=str(repo), env=env, capture_output=True, text=True, timeout=timeout
        )
        return {"rc": r.returncode, "out": (r.stdout or "") + (r.stderr or ""), "argv": argv}
    except subprocess.TimeoutExpired as exc:
        return {"rc": 124, "out": f"TIMEOUT after {timeout}s: {exc}", "argv": argv}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--repo", default="")
    ap.add_argument("--timeout", type=int, default=420)
    args = ap.parse_args()

    repo = _repo(args.repo)
    py = _venv_python(repo) if repo else None
    if repo is None or py is None:
        print(json.dumps({"ok": False, "missing": "automedia repo or .venv python"}, ensure_ascii=False))
        return 127

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="am-l5-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}

    # 1) 失败 run（无效 mode）
    home = out_dir / "home-fail"
    home.mkdir(
        parents=True, exist_ok=True
    )
    fail = _run_demo(py, repo, "bogus_mode", home, args.timeout)
    projects = home / ".automedia" / "demo" / "projects"
    fail_markers = [str(p) for p in home.rglob("DEMO.md")]
    checks["failed_run_nonzero"] = fail["rc"] not in (0, 124) and fail["rc"] != 127
    checks["failed_run_no_complete"] = "Demo complete" not in fail["out"]

    checks["failed_run_no_marker"] = not fail_markers and not any(projects.glob("**/DEMO.md"))

    # 2) 对照组（有效 mode）
    home_ok = out_dir / "home-ok"
    home_ok.mkdir(parents=True, exist_ok=True)
    ok = _run_demo(py, repo, "text_with_cover", home_ok, args.timeout)
    checks["ok_run_succeeds"] = ok["rc"] == 0
    ok_markers = list(home_ok.rglob("DEMO.md"))
    ok_projects = home_ok / ".automedia" / "demo" / "projects"
    in_project = [
        m
        for m in ok_markers
        if m.parent != ok_projects  # marker 必须在项目子目录里
    ]
    checks["ok_run_marker_in_project"] = bool(in_project)

    red = [k for k, v in checks.items() if not v]
    payload = {
        "schema": "am-partial-artifact/v1",
        "repo": str(repo),
        "checks": checks,
        "red": red,
        "ok": not red,
        "fail_run": {"rc": fail["rc"], "tail": fail["out"][-600:]},
        "ok_run": {"rc": ok["rc"], "tail": ok["out"][-400:], "markers": [str(m) for m in ok_markers][:5]},
        "out_dir": str(out_dir),
    }
    (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"ok={payload['ok']} red={red}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
