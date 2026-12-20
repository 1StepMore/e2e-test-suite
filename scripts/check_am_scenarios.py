#!/usr/bin/env python3
"""Verify AutoMedia's 170-scenario library is reachable non-interactively (am-L3).

Three things are proved, all against the product's own registries (never a
re-parse of the YAML in this repo):

1. **registry integrity** — the product loader accepts every scenario file
   (strict schema; a malformed file fails load, not run).
2. **every step has a non-interactive surface** — step ``kind`` must be in the
   product's closed set {cli, tool, file}; ``cli`` steps that invoke
   ``automedia`` must resolve to a real command path in the live CLI tree, and
   ``tool`` steps must name a tool the MCP server actually registers.
3. **the dispatcher really runs** — `automedia validate run --all --category cli`
   is executed; ``failed`` must be 0 (``unconfigured`` = declared env gate).

Exit 0 only when all three hold. Anything unresolved is printed as RED with the
scenario + step so the gap can be filed as an issue without re-deriving it.

Usage::

    python3 scripts/check_am_scenarios.py --json --out-dir /tmp/aml3
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from _venvbin import resolve_bin

WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_AM = WORKSPACE / "AutoMedia-repo"

# The driver runs INSIDE the product venv: it may import the product, this
# checker may not (it must stay runnable from the suite venv).
DRIVER = r'''
import asyncio, json, os, sys

out = {"python": sys.version.split()[0]}

# ── 1. registry (product loader = the contract) ────────────────────────────
from automedia.validation.loader import default_scenarios_dir, load_scenarios

root = default_scenarios_dir()
scenarios = load_scenarios(root)
items = []
for sc in scenarios:
    steps = []
    for st in sc.steps:
        steps.append({
            "kind": st.kind,
            "command": getattr(st, "command", None),
            "tool": getattr(st, "tool", None),
        })
    items.append({
        "name": sc.name,
        "category": getattr(sc, "category", None),
        "requires_env": list(getattr(sc, "requires_env", []) or []),
        "steps": steps,
    })
out["scenarios_dir"] = str(root)
out["scenarios"] = items

# ── 2b. MCP tool names from the real server object ─────────────────────────
try:
    from automedia.mcp.server import create_server
    _srv = create_server()
    tools = asyncio.run(_srv.list_tools())
    out["mcp_tools_count"] = len(tools)
    out["mcp_tools"] = sorted(t.name for t in tools)
except Exception as e:
    out["mcp_error"] = f"{type(e).__name__}: {e}"

print(json.dumps(out, ensure_ascii=False, default=str))
'''


def run(cmd, cwd, env, timeout):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
        return {"rc": p.returncode, "out": p.stdout, "err": p.stderr, "secs": round(time.time() - t0, 1)}
    except subprocess.TimeoutExpired as e:
        return {"rc": 124, "out": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "err": f"timeout {timeout}s", "secs": round(time.time() - t0, 1)}


POSIX_LAUNCHERS = {
    "python", "python3", "bash", "sh", "env", "rm", "mkdir", "cp", "mv", "touch",
    "cat", "ls", "sed", "awk", "grep", "find", "jq", "curl", "sleep", "unzip",
    "tar", "head", "tail", "wc", "sort", "uniq", "xargs", "test", "true", "false",
}
"""Launchers that are non-interactive by construction (engine adapters resolve
POSIX utilities the same way). Anything else must be the product CLI."""


_BOX_CORNERS = ("╭", "┌")
"""Top corners that open a rich/typer box: modern rounded (╭) and the legacy
console style Windows renders (┌). Both mean 'a section starts here'."""


def parse_subcommands(help_text: str) -> set[str]:
    """Names listed in a typer `--help` 'Commands' block.

    The section header is the only line that both contains "commands" and a
    box-drawing top corner (╭, or ┌ on Windows' legacy console); matching on the
    word alone silently drops rows whose help text happens to contain
    "commands" (e.g. ``mcp — MCP server management commands.``).
    """
    names: set[str] = set()
    in_cmds = False
    for line in help_text.splitlines():
        plain = line.replace("│", " ")
        for ch in _BOX_CORNERS + ("╮", "╰", "┐", "└", "├", "┤", "─"):
            plain = plain.replace(ch, " ")
        low = plain.lower()
        if not any(c in line for c in _BOX_CORNERS) and in_cmds and line.strip() and not line.lstrip().startswith("│"):
            in_cmds = False
        if any(c in line for c in _BOX_CORNERS) and "commands" in low:
            in_cmds = True
            continue
        if not in_cmds:
            continue
        parts = plain.split()
        if parts and re.fullmatch(r"[a-z][a-z0-9-]*", parts[0]):
            names.add(parts[0])
    return names


def probe_cli(bin_path: Path, cwd: Path, env: dict, timeout: int) -> tuple[dict[str, set[str]], str | None]:
    """Map command -> its subcommand names, by asking the product itself.

    `automedia --help` for the root, then one probe per top-level command that
    scenarios actually use.  Probes are cheap because the CLI renders help from
    static text without importing subcommand modules.
    """
    table: dict[str, set[str]] = {}
    r = run([str(bin_path), "--help"], cwd, env, timeout)
    text = (r["out"] or "") + (r["err"] or "")
    if r["rc"] != 0 and not text.strip():
        return table, f"`automedia --help` rc={r['rc']}: {(r['err'] or r['out'])[-300:]}"
    table[""] = parse_subcommands(text)
    return table, None


def resolve_cli_step(command: str, table: dict[str, set[str]], bin_path: Path,
                     cwd: Path, env: dict, timeout: int):
    """Return (resolved | None, reason). Only `automedia ...` steps are resolved here."""
    if not command:
        return None, "empty command"
    toks = command.strip().split()
    if not toks:
        return None, "empty argv"
    head = Path(toks[0]).name
    if head != "automedia":
        # Steps may legitimately drive POSIX utilities / a shell / a script; the
        # criterion is "non-interactive", not "must be the product CLI".
        if head in POSIX_LAUNCHERS or "/" in toks[0]:
            return "<script>", "script surface (non-interactive by construction)"
        return None, f"unknown launcher {head!r}"
    args = [t for t in toks[1:]]
    words = []
    for t in args:
        if t.startswith("-"):
            break
        words.append(t)
    if not words:
        return "<root>", None
    top = words[0]
    if top not in table[""]:
        return None, f"unknown command {top!r}"
    if len(words) > 1 and top not in table:
        r = run([str(bin_path), top, "--help"], cwd, env, timeout)
        table[top] = parse_subcommands((r["out"] or "") + (r["err"] or ""))
    if len(words) > 1:
        sub = words[1]
        if table.get(top) and re.fullmatch(r"[a-z][a-z0-9-]*", sub) and sub not in table[top]:
            return None, f"unknown subcommand {top} {sub!r}"
    return top, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--automedia-repo", default=str(DEFAULT_AM))
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skip-run", action="store_true", help="registry+route checks only")
    ap.add_argument("--run-category", default="cli")
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args()

    repo = Path(args.automedia_repo)
    venv_py = resolve_bin(repo, "python")
    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="am-l3-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict = {"schema": "am-scenarios/v1", "repo": str(repo), "out_dir": str(out_dir)}
    reds: list[str] = []

    if venv_py is None:
        result["error"] = f"missing product venv python: {venv_py or repo / '.venv' / 'bin' / 'python'}"
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 2

    env = dict(os.environ)
    # The agent harness exports PYTHONPATH/VIRTUAL_ENV for ITS interpreter; if
    # they leak in, the product venv imports a foreign pydantic_core and every
    # command dies with ImportError (misread as a product bug). Scrub them and
    # put the product venv first on PATH — this is the "clean room" part.
    for var in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP"):
        env.pop(var, None)
    # The venv's entry points live next to its python (POSIX bin/, Windows
    # Scripts/), and the separator is os.pathsep (';' on Windows).
    _py = resolve_bin(repo, "python")
    bindir = _py.parent if _py is not None else (repo / ".venv" / "bin")
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}"
    env.setdefault("NO_COLOR", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    driver_path = out_dir / "_driver.py"
    driver_path.write_text(DRIVER)
    r = run([str(venv_py), str(driver_path)], repo, env, args.timeout)
    (out_dir / "registry.json").write_text(r["out"] or r["err"])
    if r["rc"] != 0:
        result["error"] = f"registry driver failed rc={r['rc']}: {r['err'][-400:]}"
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 2
    reg = json.loads(r["out"])

    scenarios = reg["scenarios"]
    mcp_tools = set(reg.get("mcp_tools") or [])
    bin_path = resolve_bin(repo, "automedia")
    if bin_path is None:
        # 保持旧行为（probe_cli 会报出同一个路径错误）：只在找到时换成真实入口
        bin_path = repo / ".venv" / "bin" / "automedia"
    cli_table, cli_err = probe_cli(bin_path, repo, env, 120)
    kinds: dict[str, int] = {}
    cats: dict[str, int] = {}
    for sc in scenarios:
        cats[sc["category"]] = cats.get(sc["category"], 0) + 1
        for st in sc["steps"]:
            kinds[st["kind"]] = kinds.get(st["kind"], 0) + 1

    result["registry"] = {
        "scenarios": len(scenarios),
        "steps": sum(kinds.values()),
        "step_kinds": kinds,
        "categories": cats,
        "cli_top_commands": len(cli_table.get("", set())),
        "cli_probe_error": cli_err,
        "mcp_tools": len(mcp_tools),
        "cli_error": reg.get("cli_error"),
        "mcp_error": reg.get("mcp_error"),
    }

    # ── non-interactive surfaces ───────────────────────────────────────────
    allowed = {"cli", "tool", "file"}
    bad_kinds = {k for k in kinds if k not in allowed}
    if bad_kinds:
        reds.append(f"unknown step kinds: {sorted(bad_kinds)}")

    # ── route resolution per step ──────────────────────────────────────────
    unresolved: list[dict] = []
    cli_resolved = tool_resolved = script_surface = 0
    for sc in scenarios:
        for idx, st in enumerate(sc["steps"]):
            if st["kind"] == "cli":
                if cli_err:
                    unresolved.append({"scenario": sc["name"], "step": idx, "why": f"cli probe failed: {cli_err}"})
                    continue
                path, why = resolve_cli_step(st["command"] or "", cli_table, bin_path, repo, env, 120)
                if path == "<script>":
                    script_surface += 1
                elif path:
                    cli_resolved += 1
                else:
                    unresolved.append({"scenario": sc["name"], "step": idx,
                                       "kind": "cli", "command": (st["command"] or "")[:160], "why": why})
            elif st["kind"] == "tool":
                name = st["tool"] or ""
                if not mcp_tools:
                    unresolved.append({"scenario": sc["name"], "step": idx, "why": "mcp tool list unavailable"})
                elif name in mcp_tools:
                    tool_resolved += 1
                else:
                    unresolved.append({"scenario": sc["name"], "step": idx,
                                       "kind": "tool", "tool": name, "why": "tool not registered"})
    result["routes"] = {"cli_resolved": cli_resolved, "tool_resolved": tool_resolved,
                        "script_surface": script_surface, "unresolved": unresolved[:80],
                        "unresolved_count": len(unresolved)}
    if unresolved:
        reds.append(f"{len(unresolved)} step(s) with no resolvable non-interactive route")

    # ── dispatcher really runs ─────────────────────────────────────────────
    if not args.skip_run:
        rr = run([str(bin_path), "validate", "run", "--all", "--category", args.run_category],
                 repo, env, args.timeout)
        (out_dir / "run.log").write_text((rr["out"] or "") + (rr["err"] or ""))
        m = re.search(r"summary:\s*(.+)", rr["out"] or "")
        summary = m.group(1).strip() if m else ""
        failed = int((re.search(r"failed:\s*(\d+)", summary) or [0, 10**6])[1]) if summary else 10**6
        unconfigured = int((re.search(r"unconfigured:\s*(\d+)", summary) or [0, 0])[1]) if summary else 0
        result["run"] = {"category": args.run_category, "rc": rr["rc"], "secs": rr["secs"],
                         "summary": summary, "failed": failed, "unconfigured": unconfigured}
        # AutoMedia#842 (validate: exit 3 for unconfigured scenarios): rc=3 means
        # "some scenario is unconfigured" (a declared env gate, not a verdict —
        # see the module docstring). Accept 0 or 3 so long as nothing ``failed``;
        # rc=3 with no unconfigured count is still treated as red.
        rc_ok = rr["rc"] == 0 or (rr["rc"] == 3 and unconfigured > 0)
        if not rc_ok or failed != 0:
            reds.append(f"dispatcher run failed: rc={rr['rc']} summary={summary!r}")

    result["red"] = reds
    result["ok"] = not reds
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        reg_s = result["registry"]
        print(f"scenarios {reg_s['scenarios']} / steps {reg_s['steps']} {reg_s['step_kinds']}")
        print(f"routes: cli {cli_resolved} + tool {tool_resolved} + script {script_surface}, "
              f"unresolved {result['routes']['unresolved_count']}")
        if "run" in result:
            print(f"run[{result['run']['category']}]: rc={result['run']['rc']} {result['run']['summary']}")
        for x in reds:
            print(f"  RED {x}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
