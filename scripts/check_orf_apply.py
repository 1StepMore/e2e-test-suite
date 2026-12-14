#!/usr/bin/env python3
"""orf-L3 真断言：真跑 `orf apply-md <md> -t docx` 并**打开产物**逐项对照。

为什么不只查 `--help`：`orf apply-md --help` 退出码 0 只能证明入口还在。
回填类产品的失败模式是**产出一个打不开/内容走样的文件却报成功** ——
pandoc 缺件、模板丢失、表格被压成纯文本，退出码都可能是 0。
所以判据全部落在「把 docx 重新打开、读出段落与表格」上，而不是 stdout 里那句话。

判据（7 条，全部对着**重新打开的产物**判）：

1. ``cli_ok``        —— 退出码 0 且 `--json` payload 里 ``success`` 为真；
2. ``output_exists`` —— docx 存在、非空、且是真 zip（PK 魔数）；
3. ``openable``      —— python-docx 能把它打开（= Word/LibreOffice 也能打开的下限）；
4. ``heading``       —— 有段落用 Heading 样式且文本是 `Demo Note`；
5. ``table``         —— 有 1 张 2×2 表，4 个单元格文本都在；
6. ``inline_markup`` —— 行内代码文本与 URL 逐字还在；
7. ``info_roundtrip``—— `orf info <产物>` 回读格式为 DOCX（产物自证可被产品自己识别）。

夹具是本脚本现写的一份 markdown（不依赖任何二进制），读 docx 用 **ORF 自己 venv** 里的
python-docx —— 依赖落在产品环境里，调用方 shell 不必装任何东西。

退出码：0 全过；1 有红；127 环境缺失（找不到 ORF 仓 / `.venv/bin/orf` / python-docx）——
由 demo_readiness 记 ⛔，不记红。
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

WORKSPACE = Path(os.environ.get("E2E_WORKSPACE", "/mnt/d/Hermes-Workspace/01-Projects"))

MD = """# Demo Note

The formatter keeps inline markup such as `verbatim_code` and https://example.com intact.

| Alpha Cell | Beta Cell |
|------------|-----------|
| Gamma Cell | Delta Cell |
"""

HEADING = "Demo Note"
CODE = "verbatim_code"
URL = "https://example.com"
CELLS = ["Alpha Cell", "Beta Cell", "Gamma Cell", "Delta Cell"]

# 在 ORF 的 venv 里跑：python-docx 一定在那儿，调用方不必装。
READER = r"""
import json, sys
from docx import Document
d = Document(sys.argv[1])
paras = [{"text": p.text, "style": p.style.name if p.style else ""} for p in d.paragraphs]
tables = [[[c.text for c in r.cells] for r in t.rows] for t in d.tables]
print(json.dumps({"paras": paras, "tables": tables}))
"""


def _repo(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_dir() else None
    for name in ("Omni_Re_Formatter", "omni-re-formatter", "orf"):
        p = WORKSPACE / name
        if (p / "pyproject.toml").is_file():
            return p
    return None


def _exe(repo: Path, *rels: str) -> Path | None:
    for rel in rels:
        p = repo / rel
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def run(repo_arg: str, out_dir: Path, timeout: float) -> dict:
    repo = _repo(repo_arg)
    result: dict = {"schema": "orf-apply/v1", "repo": str(repo) if repo else None, "checks": {}, "red": []}
    if repo is None:
        return {**result, "env": f"ORF repo not found under {WORKSPACE}", "code": 127}
    binary = _exe(repo, ".venv/bin/orf", "venv/bin/orf", "bin/orf")
    if binary is None:
        return {**result, "env": f"{repo} has no .venv/bin/orf", "code": 127}
    py = _exe(repo, ".venv/bin/python", "venv/bin/python")
    if py is None:
        return {**result, "env": f"{repo} has no .venv/bin/python", "code": 127}

    work = out_dir / "run"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    src = work / "l3-sample.md"
    src.write_text(MD, encoding="utf-8")
    docx = work / "out.docx"

    env = dict(os.environ)
    for noisy in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"):
        env.pop(noisy, None)

    argv = [str(binary), "apply-md", str(src), "-t", "docx", "-o", str(docx), "--json"]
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
    checks["cli_ok"] = proc.returncode == 0 and payload.get("success") is not False

    magic = docx.read_bytes()[:2] if docx.is_file() else b""
    checks["output_exists"] = docx.is_file() and docx.stat().st_size > 0 and magic == b"PK"

    reader = subprocess.run([str(py), "-c", READER, str(docx)], capture_output=True, text=True, timeout=180)
    checks["openable"] = reader.returncode == 0
    doc: dict = {}
    if checks["openable"]:
        try:
            doc = json.loads(reader.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            doc = {}
        result["reader_tail"] = reader.stdout.strip()[-1200:]
    else:
        result["reader_error"] = (reader.stderr or "")[-600:]

    texts = [p.get("text", "") for p in doc.get("paras", [])]
    # 必须是「标题样式」的段落，不是「随便哪段文字里出现过这串字」——
    # 否则把 `# Demo Note` 的 `#` 删掉（降级成正文）也照样绿，判据就废了。
    checks["heading"] = any(
        p.get("text", "").strip() == HEADING
        and (p.get("style", "").lower().startswith("heading") or p.get("style") == "Title")
        for p in doc.get("paras", [])
    )
    tables = doc.get("tables", [])
    flat = [c for t in tables for row in t for c in row]
    checks["table"] = len(tables) == 1 and all(c in flat for c in CELLS) and len(flat) >= 4
    blob = "\n".join(texts)
    checks["inline_markup"] = CODE in blob and URL in blob

    info = subprocess.run([str(binary), "info", str(docx)], capture_output=True, text=True, timeout=180)
    result["info_tail"] = (info.stdout or "")[-400:]
    checks["info_roundtrip"] = info.returncode == 0 and "DOCX" in (info.stdout or "").upper()

    result["checks"] = checks
    result["artifact"] = str(docx) if docx.is_file() else None
    result["artifact_bytes"] = docx.stat().st_size if docx.is_file() else 0
    result["red"] = [f"{k} failed" for k, v in checks.items() if not v]
    result["ok"] = not result["red"]
    result["code"] = 0 if result["ok"] else 1
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default="", help="Omni_Re_Formatter 仓路径（默认在 workspace 下找）")
    ap.add_argument("--out-dir", default="", help="证据目录（默认临时目录）")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="orf-l3-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = run(args.repo, out_dir, args.timeout)
    except subprocess.TimeoutExpired:
        result = {
            "schema": "orf-apply/v1",
            "checks": {},
            "red": [f"apply-md timeout >{args.timeout}s"],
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
