#!/usr/bin/env python3
"""opp-L6 真断言：wheel 必须自带 config/default.yaml，且在仓外能定位到它。

为什么要有这个脚本（而不是 grep pyproject 里某个关键字）：
原来的 `opp-L6.wheel-config` 只是 grep `package-data|package_data` —— 那是 setuptools 的词，
而 OPP 的 build backend 是 **hatchling**（用 force-include）。关键字对不上就会把「其实已经修好」
的仓判红；反过来，就算关键字命中也不证明 wheel 里**真的**有那份 yaml。
真判据只能靠建 wheel + 打开 zip 看 + 在仓外 cwd 跑一遍配置定位（OPP#200）。

判据：

1. ``wheel_built``         —— 能建出 wheel；
2. ``wheel_has_config``    —— wheel 的 zip 里存在 ``opp/config/default.yaml``；
3. ``packaged_resolves``   —— 把 wheel 解包到临时目录、以它为 sys.path、cwd 指向另一个空目录、
   不带 ``OPP_CONFIG_PATH`` 时 `OPPConfig()` 能起来且 `config_path` 落在解包目录内；
4. ``explicit_still_wins`` —— 对照组：``OPP_CONFIG_PATH`` 指向一个自造 config 时，它仍然赢（#206 语义没被破坏）。

退出码：0 全过；1 有红；127 环境缺失（找不到 OPP 仓 / .venv python / 没装 hatchling）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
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
    for name in ("Omni_Pre_Processor", "omni-pre-processor", "omni_pre_processor"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _venv_python(repo: Path) -> Path | None:
    return resolve_bin(repo, "python")


def _clean_env(home: Path | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME", "OPP_CONFIG_PATH"}
    }
    if home is not None:
        apply_isolated_home(env, home)
    return env


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--repo", default="")
    args = ap.parse_args()

    repo = _repo(args.repo)
    py = _venv_python(repo) if repo else None
    if repo is None or py is None:
        print(json.dumps({"ok": False, "missing": "OPP repo or .venv python"}, ensure_ascii=False))
        return 127

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="opp-l6-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}

    # 1) build the wheel — hatchling lives in neither the repo venv nor the
    #    system python, so use `uv build --wheel` (same tool the repo's Makefile
    #    documents) and fall back to `python -m build` when uv is absent.
    whl_dir = out_dir / "wheel"
    whl_dir.mkdir(exist_ok=True)
    uv_bin = shutil.which("uv")
    if uv_bin:
        argv = [uv_bin, "build", "--wheel", "--out-dir", str(whl_dir), str(repo)]
    else:
        argv = [str(py), "-m", "build", "--wheel", "--outdir", str(whl_dir), str(repo)]
    r = subprocess.run(
        argv,
        cwd=str(out_dir),
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=900,
    )
    whls = sorted(whl_dir.glob("*.whl"))
    checks["wheel_built"] = r.returncode == 0 and bool(whls)
    if not whls:
        payload = {"ok": False, "checks": checks, "red": ["wheel_built"], "stderr_tail": r.stderr[-800:]}
        (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"ok=False red={['wheel_built']}")
        return 1

    whl = whls[0]
    with zipfile.ZipFile(whl) as zf:
        names = zf.namelist()
    checks["wheel_has_config"] = "opp/config/default.yaml" in names

    # 2) unpack the wheel and resolve the config from outside the repo
    unpacked = out_dir / "unpacked"
    if unpacked.exists():
        shutil.rmtree(unpacked)
    with zipfile.ZipFile(whl) as zf:
        zf.extractall(unpacked)
    elsewhere = out_dir / "elsewhere"
    elsewhere.mkdir(exist_ok=True)

    probe = (
        "import json; from opp.config import OPPConfig; "
        "cfg = OPPConfig(); print(json.dumps({'path': str(cfg.config_path)}))"
    )
    env = _clean_env(home=out_dir / "home")
    env["PYTHONPATH"] = str(unpacked)
    r2 = subprocess.run(
        [str(py), "-c", probe],
        cwd=str(elsewhere),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    p2 = ""
    try:
        p2 = json.loads((r2.stdout or "").strip().splitlines()[-1])["path"]
    except Exception:
        p2 = ""
    checks["packaged_resolves"] = r2.returncode == 0 and str(unpacked) in p2

    # 3) control: an explicit OPP_CONFIG_PATH must still win (#206)
    custom = out_dir / "custom_opp.yaml"
    custom.write_text("pdf: simple\nhtml: simple\nop_filename: custom-probe\n", encoding="utf-8")
    env3 = dict(env)
    env3["OPP_CONFIG_PATH"] = str(custom)
    r3 = subprocess.run(
        [str(py), "-c", probe], cwd=str(elsewhere), env=env3, capture_output=True, text=True, timeout=300
    )
    p3 = ""
    try:
        p3 = json.loads((r3.stdout or "").strip().splitlines()[-1])["path"]
    except Exception:
        p3 = ""
    checks["explicit_still_wins"] = r3.returncode == 0 and Path(p3).resolve() == custom.resolve()

    red = [k for k, v in checks.items() if not v]
    payload = {
        "schema": "opp-wheel-config/v1",
        "repo": str(repo),
        "wheel": str(whl),
        "checks": checks,
        "red": red,
        "ok": not red,
        "detail": {
            "build_rc": r.returncode,
            "build_err_tail": r.stderr[-400:],
            "packaged_path": p2,
            "explicit_path": p3,
            "probe_err_tail": (r2.stderr or "")[-400:],
        },
        "out_dir": str(out_dir),
    }
    (out_dir / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"ok={payload['ok']} red={red}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
