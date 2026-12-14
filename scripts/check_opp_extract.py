#!/usr/bin/env python3
"""opp-L3 真断言：真跑 `opp <docx> --target-format md` 并逐项对照**产物**。

为什么不只查 `--help`：`opp --help` 退出码 0 只能证明入口还在，证明不了
「docx 里的标题/表格/行内代码真被抽出来且没变形」。抽取类产品的失败模式恰恰是
**静默降级**（docling 不可用 → 退到 readability，正文可能只剩一段），
退出码照样是 0。

判据（每条都落在**打开过的产物**上）：

1. ``cli_ok``        —— 退出码 0 且 JSON 里 ``success`` 为真；
2. ``output_exists`` —— markdown 产物存在且非空；
3. ``heading``       —— 标题文本逐字还在（`# Demo Note`）；
4. ``inline_code``   —— 行内代码逐字还在（`` `verbatim_code` ``）；
5. ``url``           —— 链接目标逐字还在（`https://example.com`）；
6. ``table``         —— 表格被抽成 markdown 表：表头行、分隔行、4 个单元格文本都在；
7. ``manifest``      —— `out_manifest.json` 存在且引用了输入文件名（产物可追溯）。

夹具在运行时用**OPP 自己的 venv** 里的 python-docx 造出来 —— 依赖落在产品环境里
（那正是 demo 用户手上有的），本脚本不要求调用方 shell 装任何东西。

退出码：0 全过；1 有红；127 环境缺失（找不到 OPP 仓 / `.venv/bin/opp` / python-docx）——
由 demo_readiness 记 ⛔，不记红。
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
WORKSPACE = Path(os.environ.get("E2E_WORKSPACE", "/mnt/d/Hermes-Workspace/01-Projects"))

HEADING = "Demo Note"
CODE = "verbatim_code"
URL = "https://example.com"
CELLS = ["Alpha Cell", "Beta Cell", "Gamma Cell", "Delta Cell"]

# 用 OPP 仓自己的解释器造夹具：python-docx 一定在那个 venv 里，调用方不必装。
BUILDER = """
import sys
from pathlib import Path
from docx import Document
dest = Path(sys.argv[1])
doc = Document()
doc.add_heading("Demo Note", level=1)
doc.add_paragraph("The extractor keeps inline markup such as `verbatim_code` and https://example.com intact.")
t = doc.add_table(rows=2, cols=2)
cells = [["Alpha Cell", "Beta Cell"], ["Gamma Cell", "Delta Cell"]]
for r in range(2):
    for c in range(2):
        t.cell(r, c).text = cells[r][c]
doc.save(dest)
print(dest)
"""


def _repo(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_dir() else None
    for name in ("Omni_Pre_Processor", "omni-pre-processor", "opp"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _bin(repo: Path) -> Path | None:
    for rel in (".venv/bin/opp", "venv/bin/opp", "bin/opp"):
        p = repo / rel
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _py(repo: Path) -> Path | None:
    for rel in (".venv/bin/python", "venv/bin/python"):
        p = repo / rel
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _table_rows(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith("|") and line.strip().endswith("|")
    ]


def run(repo_arg: str, out_dir: Path, timeout: float) -> dict:
    repo = _repo(repo_arg)
    result: dict = {"schema": "opp-extract/v1", "repo": str(repo) if repo else None, "checks": {}, "red": []}
    if repo is None:
        return {**result, "env": f"OPP repo not found under {WORKSPACE}", "code": 127}
    binary = _bin(repo)
    if binary is None:
        return {**result, "env": f"{repo} has no .venv/bin/opp", "code": 127}
    py = _py(repo)
    if py is None:
        return {**result, "env": f"{repo} has no .venv/bin/python", "code": 127}

    work = out_dir / "run"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    src = work / "l3-sample.docx"

    built = subprocess.run(
        [str(py), "-c", BUILDER, str(src)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if built.returncode != 0 or not src.is_file():
        return {
            **result,
            "env": f"cannot build docx fixture (python-docx?): {(built.stderr or '')[-400:]}",
            "code": 127,
        }

    out = work / "out"
    # 注意：`opp -o` 收的是**产物文件路径**，不是目录。传一个已存在的目录会得到
    # `[Errno 21] Is a directory`（无提示、退出码 1）—— 这里不预建目录，按文件用。
    argv = [str(binary), str(src), "-o", str(out), "--target-format", "md", "--json", "--no-cache"]
    env = dict(os.environ)
    for noisy in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"):
        env.pop(noisy, None)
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

    text = ""
    produced = None
    for cand in (out, out / "l3-sample.md"):
        if cand.is_file():
            produced, text = cand, cand.read_text(encoding="utf-8", errors="replace")
            break
        if cand.is_dir():
            for f in sorted(cand.glob("*.md")):
                produced, text = f, f.read_text(encoding="utf-8", errors="replace")
                break
            if produced is not None:
                break
    checks["output_exists"] = bool(text.strip())
    checks["heading"] = f"# {HEADING}" in text
    checks["inline_code"] = f"`{CODE}`" in text
    checks["url"] = URL in text
    rows = _table_rows(text)
    header = any(all(c in rows[i] for c in CELLS[:2]) for i in range(len(rows)))
    sep = any(re.fullmatch(r"\|[\s:|-]+\|", r) for r in rows)
    body = all(any(c in r for r in rows) for c in CELLS)
    checks["table"] = header and sep and body

    manifest = out.parent / "out_manifest.json"
    if not manifest.is_file():
        manifest = out / "out_manifest.json"
    traceable = False
    if manifest.is_file():
        try:
            blob = manifest.read_text(encoding="utf-8", errors="replace")
        except OSError:
            blob = ""
        traceable = "l3-sample.docx" in blob
    checks["manifest"] = traceable

    result["checks"] = checks
    result["artifact"] = str(produced) if produced else None
    result["artifact_bytes"] = len(text.encode("utf-8"))
    result["red"] = [f"{k} failed" for k, v in checks.items() if not v]
    result["ok"] = not result["red"]
    result["code"] = 0 if result["ok"] else 1
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default="", help="Omni_Pre_Processor 仓路径（默认在 workspace 下找）")
    ap.add_argument("--out-dir", default="", help="证据目录（默认临时目录）")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="opp-l3-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = run(args.repo, out_dir, args.timeout)
    except subprocess.TimeoutExpired:
        result = {
            "schema": "opp-extract/v1",
            "checks": {},
            "red": [f"cli timeout >{args.timeout}s"],
            "ok": False,
            "code": 1,
        }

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
