#!/usr/bin/env python3
"""ol-L3 真断言：真跑 `ol translate-md` 并把译文与原文逐项对照。

为什么要有这个脚本（而不是只查 `--help` 退出码）：
`--help` 存在只能证明「入口还没被删掉」，证明不了这条路径**真能翻译**、
也证明不了**行内标记与机器 token 在翻译后还活着**。2026-12-14 实测：
同一个文件里 `` `code` `` 与链接都完好，但时间码 `00:01:23,450` 被翻成了全角
`00：01：23，450` —— `--help` 断言对此一无所知，SRT 解析器却会当场失配
（Omni_Localizer#286）。

判据（每条都落在**打开过的产物**上）：

1. ``cli_ok``          —— 退出码 0 且 JSON 里 ``success`` 为真；
2. ``output_exists``   —— 输出 markdown 存在且非空；
3. ``structure``       —— 标题数与列表项数与原文一致（译文不许把结构吃掉）；
4. ``markup``          —— 行内代码与链接目标**逐字**还在；
5. ``machine_token``   —— 时间码 ``00:01:23,450`` **半角逐字**还在（全角即红）；
6. ``translated``      —— 译文里出现 CJK（否则就是没翻）；
7. ``no_untranslated``  —— 产品自报 ``untranslated_units == 0``。

退出码：0 全过；1 有红；127 环境缺失（找不到 OL 仓或 `.venv/bin/ol`）—— 由
demo_readiness 记 ⛔，不记红（缺的是机器环境，不是产品能力）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURE = HERE.parent / "fixtures" / "ol" / "l3-sample.md"
# 翻译要真调 LLM：用夹具配置（只保留本机真有 key 的模型、每池至少两档），
# 免得这一格的读数取决于调用者 shell 里恰好 export 了哪些 *_API_KEY。
DEFAULT_CONFIG = HERE.parent / "fixtures" / "ol" / "l3-config.yaml"
WORKSPACE = Path(os.environ.get("E2E_WORKSPACE", "/mnt/d/Hermes-Workspace/01-Projects"))
CJK = re.compile(r"[\u4e00-\u9fff]")


def _repo(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_dir() else None
    for name in ("Omni_Localizer", "omni-localizer", "omni_localizer"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _bin(repo: Path) -> Path | None:
    for rel in (".venv/bin/ol", "venv/bin/ol", "bin/ol"):
        p = repo / rel
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _headings(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.lstrip().startswith("#"))


def _bullets(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.lstrip().startswith(("- ", "* ")))


def run(repo_arg: str, fixture_arg: str, out_dir: Path, timeout: float) -> dict:
    repo = _repo(repo_arg)
    result: dict = {"schema": "ol-translate/v1", "repo": str(repo) if repo else None, "checks": {}, "red": []}
    if repo is None:
        return {**result, "env": f"OL repo not found under {WORKSPACE}", "code": 127}
    binary = _bin(repo)
    if binary is None:
        return {**result, "env": f"{repo} has no .venv/bin/ol", "code": 127}

    fixture = Path(fixture_arg) if fixture_arg else DEFAULT_FIXTURE
    if not fixture.is_file():
        return {**result, "env": f"fixture missing: {fixture}", "code": 127}

    work = out_dir / "run"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    src = work / fixture.name
    shutil.copy2(fixture, src)
    out = work / "out"
    out.mkdir(exist_ok=True)

    argv = [str(binary), "translate-md", str(src), "-o", str(out), "-s", "en", "-t", "zh", "--no-cache", "--json"]
    if DEFAULT_CONFIG.is_file():
        argv += ["-c", str(DEFAULT_CONFIG)]
    env = dict(os.environ)
    for noisy in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"):
        env.pop(noisy, None)
    # Config discovery is env-driven: without OL_CONFIG_PATH the CLI can pick a
    # model pool whose API key is absent and fail before translating anything.
    # Pin the repo's own config so the reading depends on the product, not on
    # whatever the caller's shell happens to export.
    if not env.get("OL_CONFIG_PATH"):
        candidate = repo / "config" / "default.yaml"
        if candidate.is_file():
            env["OL_CONFIG_PATH"] = str(candidate)
    proc = subprocess.run(argv, cwd=str(repo), capture_output=True, text=True, timeout=timeout, env=env)
    result["argv"] = argv
    result["rc"] = proc.returncode
    result["stdout_tail"] = (proc.stdout or "")[-2000:]
    result["stderr_tail"] = (proc.stderr or "")[-2000:]

    payload: dict = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
    result["payload"] = payload

    checks: dict[str, bool] = {}
    checks["cli_ok"] = proc.returncode == 0 and bool(payload.get("success"))
    produced = out / fixture.name
    text = produced.read_text(encoding="utf-8") if produced.is_file() else ""
    checks["output_exists"] = bool(text.strip())
    source = fixture.read_text(encoding="utf-8")
    checks["structure"] = bool(text) and _headings(text) == _headings(source) and _bullets(text) == _bullets(source)
    checks["markup"] = "`code`" in text and "https://example.com" in text
    checks["machine_token"] = "00:01:23,450" in text
    checks["translated"] = bool(CJK.search(text))
    checks["no_untranslated"] = payload.get("untranslated_units") in (0, "0")

    result["checks"] = checks
    result["artifact"] = str(produced) if produced.is_file() else None
    result["artifact_bytes"] = len(text.encode("utf-8"))
    result["red"] = [f"{k} failed" for k, v in checks.items() if not v]
    result["ok"] = not result["red"]
    result["code"] = 0 if result["ok"] else 1
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default="", help="Omni_Localizer 仓路径（默认在 workspace 下找）")
    ap.add_argument("--fixture", default="", help="夹具 markdown（默认 fixtures/ol/l3-sample.md）")
    ap.add_argument("--out-dir", default="", help="证据目录（默认临时目录）")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="ol-l3-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = run(args.repo, args.fixture, out_dir, args.timeout)
    except subprocess.TimeoutExpired:
        result = {"schema": "ol-translate/v1", "checks": {}, "red": [f"cli timeout >{args.timeout}s"], "ok": False, "code": 1}

    (out_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        for k, v in result.get("checks", {}).items():
            print(f"{'PASS' if v else 'FAIL'}  {k}")
        for line in result.get("red", []):
            print(f"  red: {line}")
    return int(result.get("code", 1))


if __name__ == "__main__":
    sys.exit(main())
