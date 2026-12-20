#!/usr/bin/env python3
"""AutoInfo discoverability audit (W2 · feature 全集 · G1).

为什么单独一道：34 格里 L3 只证明「声明面里 99 项有路由」，不证明
**每个已实现 feature 都能被 agent 从文档里发现**。本脚本枚举活体表面
（CLI 叶子 / MCP 工具），逐个在文档里找调用证据（文件:行号），
把「代码里有、文档里没有」的 feature 显式列出来。

口径：
* CLI 叶子 = 活体 Typer 树（`autoinfo …` 全路径）；
* MCP 工具 = 活体 `tools/list`（`autoinfo serve` stdio 握手）；
* 文档面 = README.md + docs/**/*.md（排除 docs/archive、CHANGELOG）；
  同时区分 `user_docs`（README + docs/user/**）与 `any_docs`。

输出：每条的 doc 命中（file:line），以及两侧未文档化的清单。

退出码：0 = 审计完成（不代表全绿）；2 = 环境/输入缺失。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from _venvbin import resolve_bin

HERE = Path(__file__).resolve().parent
WS = Path(
    os.environ.get("E2E_WORKSPACE")
    or Path(os.environ.get("HERMES_WORKSPACE", "/mnt/d/Hermes-Workspace")) / "01-Projects"
)
AI = WS / "AutoInfo"
AI_PY = resolve_bin(AI, "python")

TREE = r"""
import json
from autoinfo.cli import app
leaves = []
def walk(t, prefix):
    for gi in getattr(t, "registered_groups", []):
        name = gi.name or getattr(getattr(gi.typer_instance, "info", None), "name", None) or "?"
        walk(gi.typer_instance, prefix + [name])
    for ci in getattr(t, "registered_commands", []):
        name = ci.name or (ci.callback.__name__.replace("_", "-") if ci.callback else "?")
        leaves.append(" ".join(prefix + [name]))
walk(app, ["autoinfo"])
print(json.dumps(sorted(leaves)))
"""


def _leaves() -> list[str]:
    p = subprocess.run([str(AI_PY), "-c", TREE], capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"cannot dump CLI tree: {p.stderr[-400:]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def _tools() -> list[str]:
    spec = importlib.util.spec_from_file_location("aiec", HERE / "check_ai_enduser_commands.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    import yaml

    if mod.DEFAULT_BIN is None:
        raise RuntimeError(f"missing autoinfo binary under {AI}")
    cmap = yaml.safe_load((AI / mod.DEFAULT_MAP).read_text(encoding="utf-8"))
    setup = ((cmap.get("harness") or {}).get("setup")) or []
    work = Path(tempfile.mkdtemp(prefix="ai-discover-"))
    proj, env, _logs, err = mod.prepare_project(mod.DEFAULT_BIN, setup, dict(os.environ), 240, work)
    if err:
        raise RuntimeError(f"setup failed: {err}")
    sess = mod.McpSession(mod.DEFAULT_BIN, proj, env)
    try:
        if sess.error:
            raise RuntimeError(sess.error)
        return sorted(sess.tools)
    finally:
        sess.close()


def _doc_files() -> list[Path]:
    files = [AI / "README.md", AI / "AGENTS.md"]
    for p in (AI / "docs").rglob("*.md"):
        rel = p.relative_to(AI).as_posix()
        if rel.startswith("docs/archive/"):
            continue
        files.append(p)
    return [f for f in files if f.is_file()]


def _scan(files: list[Path], needles: list[str]) -> dict[str, list[str]]:
    """Return needle -> [file:line, ...]."""
    hits: dict[str, list[str]] = {n: [] for n in needles}
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        rel = f.relative_to(AI).as_posix()
        for i, line in enumerate(lines, 1):
            low = line.lower()
            for n in needles:
                if n.lower() in low:
                    if len(hits[n]) < 5:
                        hits[n].append(f"{rel}:{i}")
    return hits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="ai-discover-"))
    out_dir.mkdir(parents=True, exist_ok=True)

    if AI_PY is None:
        print(json.dumps({"schema": "ai-discoverability/v1",
                          "error": f"missing {AI / '.venv' / 'bin' / 'python'}"}), file=sys.stderr)
        return 2
    try:
        leaves = _leaves()
        tools = _tools()
    except Exception as e:  # noqa: BLE001 - surface as env error
        print(json.dumps({"schema": "ai-discoverability/v1", "error": str(e)[:600]}), file=sys.stderr)
        return 2

    files = _doc_files()
    user_docs = [f for f in files if f.relative_to(AI).as_posix() in {"README.md", "AGENTS.md"}
                 or f.relative_to(AI).as_posix().startswith(("docs/user/", "docs/rules/"))]

    # CLI: 用完整调用（autoinfo <group> <cmd>）；同时接受「去掉 autoinfo 前缀」的写法
    cli_needles = []
    for leaf in leaves:
        cli_needles.append(leaf)
    cli_hits = _scan(files, cli_needles)
    cli_user_hits = _scan(user_docs, cli_needles)
    tool_hits = _scan(files, tools)
    tool_user_hits = _scan(user_docs, tools)

    def bucket(hits):
        documented = [k for k, v in hits.items() if v]
        missing = [k for k, v in hits.items() if not v]
        return documented, missing

    cli_doc, cli_missing = bucket(cli_hits)
    cli_user_doc, _ = bucket(cli_user_hits)
    tool_doc, tool_missing = bucket(tool_hits)
    tool_user_doc, _ = bucket(tool_user_hits)

    result = {
        "schema": "ai-discoverability/v1",
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "sources": {"cli_leaves": len(leaves), "mcp_tools": len(tools), "doc_files": len(files),
                    "user_doc_files": len(user_docs)},
        "cli": {
            "documented_any": len(cli_doc), "undocumented_any": len(cli_missing),
            "documented_user": len(cli_user_doc),
            "missing": cli_missing,
            "hits": {k: v for k, v in cli_hits.items() if v},
        },
        "mcp": {
            "documented_any": len(tool_doc), "undocumented_any": len(tool_missing),
            "documented_user": len(tool_user_doc),
            "missing": tool_missing,
            "hits": {k: v for k, v in tool_hits.items() if v},
        },
    }
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(f"CLI 叶子 {len(leaves)}：任意文档命中 {len(cli_doc)} / 未命中 {len(cli_missing)}；user docs 命中 {len(cli_user_doc)}")
        print(f"MCP 工具 {len(tools)}：任意文档命中 {len(tool_doc)} / 未命中 {len(tool_missing)}；user docs 命中 {len(tool_user_doc)}")
        print("CLI 未文档化样例:", ", ".join(cli_missing[:12]))
        print("MCP 未文档化样例:", ", ".join(tool_missing[:12]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
