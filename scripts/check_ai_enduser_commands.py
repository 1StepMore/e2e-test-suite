#!/usr/bin/env python3
"""Verify AutoInfo's end-user declaration surface has a non-interactive route (ai-L3).

Reads two specs from the AutoInfo repo:

* ``docs/dev/specs/end-user-matrix.yaml``  — the 99-item report-demand surface
  (the *declaration*: what the product claims to do).
* ``docs/dev/specs/end-user-commands.yaml`` — the authored *command map*
  (item id -> how an agent actually reaches it).

and proves, per item:

* ``implemented`` / ``env-gated``  => at least one check, and every check passes.
* ``not-implemented``              => no check (a route would contradict the claim).

Check kinds:

* ``cli``  — argv appended to ``autoinfo --json``; run inside a throwaway
  project (fresh HOME + ``autoinfo init --demo …``); stdout must parse as JSON,
  rc must equal ``expect_rc`` (default 0), and every ``expect`` substring must
  appear in the *compact* re-serialisation of that JSON (formatting-independent).
* ``tool`` — MCP tool name; must exist in the live ``tools/list``. With
  ``schema_contains`` the token must appear in the tool's inputSchema (static
  surface proof); with ``expect`` the tool is really called (``args`` applied)
  and the token must appear in the compact JSON of its response.

Exit codes: 0 = every declared item has a working route; 1 = at least one
declared item has no route or a failing route; 2 = harness/bad input.

Usage::

    python3 scripts/check_ai_enduser_commands.py --json --out-dir /tmp/ail3
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml
from _venvbin import apply_isolated_home, resolve_bin

WORKSPACE = Path(__file__).resolve().parents[2]          # …/01-Projects
DEFAULT_AI = WORKSPACE / "AutoInfo"
DEFAULT_BIN = resolve_bin(DEFAULT_AI, "autoinfo")
DEFAULT_SPEC = "docs/dev/specs/end-user-matrix.yaml"
DEFAULT_MAP = "docs/dev/specs/end-user-commands.yaml"


# ── helpers ────────────────────────────────────────────────────────────────
def compact(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def run(cmd, cwd, env, timeout):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True,
                           text=True, timeout=timeout)
        return {"rc": p.returncode, "out": p.stdout, "err": p.stderr,
                "elapsed": round(time.time() - t0, 2), "timeout": False}
    except subprocess.TimeoutExpired as e:
        return {"rc": 124, "out": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "err": f"timeout after {timeout}s", "elapsed": round(time.time() - t0, 2),
                "timeout": True}


class McpSession:
    """Minimal MCP stdio client (initialize -> tools/list -> tools/call)."""

    def __init__(self, bin_path: Path, cwd: Path, env: dict, timeout: int = 180):
        self.timeout = timeout
        self.proc = subprocess.Popen([str(bin_path), "serve"], cwd=str(cwd), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.q: queue.Queue = queue.Queue()
        self.stdin = self.proc.stdin
        assert self.stdin is not None, "mcp stdin unavailable"
        threading.Thread(target=self._reader, daemon=True).start()
        self._id = 0
        self.tools: dict[str, dict] = {}
        self.error: str | None = None
        try:
            self._send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                      "clientInfo": {"name": "ai-l3-checker", "version": "1"}})
            self._wait()
            self._notify("notifications/initialized", {})
            self._send("tools/list", {})
            res = self._wait()
            for t in (res or {}).get("result", {}).get("tools", []):
                self.tools[t["name"]] = t
        except Exception as e:  # pragma: no cover - harness failure
            self.error = f"mcp handshake failed: {e}"

    def _reader(self):
        for line in self.proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except json.JSONDecodeError:
                continue

    def _send(self, method, params):
        self._id += 1
        self.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id,
                                          "method": method, "params": params}) + "\n")
        self.stdin.flush()

    def _notify(self, method, params):
        self.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method,
                                          "params": params}) + "\n")
        self.stdin.flush()

    def _wait(self):
        end = time.time() + self.timeout
        while time.time() < end:
            try:
                msg = self.q.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                return None
            if msg.get("id") == self._id:
                return msg
        return None

    def call(self, name, args):
        self._send("tools/call", {"name": name, "arguments": args or {}})
        msg = self._wait()
        if not msg:
            return {"ok": False, "error": "no response"}
        if "error" in msg:
            return {"ok": False, "error": compact(msg["error"])[:400]}
        try:
            text = msg["result"]["content"][0]["text"]
            return {"ok": True, "data": json.loads(text), "raw": text}
        except Exception:
            return {"ok": False, "error": "unparseable tool result"}

    def close(self):
        try:
            self.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def prepare_project(bin_path: Path, setup: list[list[str]], env: dict, timeout: int,
                    work_root: Path):
    home = work_root / "home"
    proj = work_root / "project"
    home.mkdir(parents=True, exist_ok=True)
    proj.mkdir(parents=True, exist_ok=True)
    env = dict(env)
    apply_isolated_home(env, home)
    env.pop("AUTOINFO_CONFIG_DIR", None)
    logs = []
    for argv in setup:
        r = run([str(bin_path), *argv], proj, env, timeout)
        logs.append({"argv": argv, "rc": r["rc"], "stderr_tail": r["err"][-400:]})
        if r["rc"] != 0:
            return proj, env, logs, f"setup failed: {' '.join(argv)} rc={r['rc']}"
    return proj, env, logs, None


# ── main ───────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--autoinfo-repo", default=str(DEFAULT_AI))
    ap.add_argument("--autoinfo-bin", default=None)
    ap.add_argument("--spec", default=DEFAULT_SPEC, help="path relative to --autoinfo-repo")
    ap.add_argument("--map", dest="map_path", default=DEFAULT_MAP, help="path relative to --autoinfo-repo")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", default=None, help="comma separated item ids")
    ap.add_argument("--cmd-timeout", type=int, default=120)
    args = ap.parse_args()

    ai_repo = Path(args.autoinfo_repo)
    bin_path = Path(args.autoinfo_bin) if args.autoinfo_bin else DEFAULT_BIN
    spec_path = ai_repo / args.spec
    map_path = ai_repo / args.map_path
    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="ai-l3-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="ai-l3-proj-"))

    result: dict = {"schema": "ai-enduser-commands/v1",
                    "generated_at": datetime.now(UTC).isoformat(),
                    "spec": str(spec_path), "map": str(map_path),
                    "out_dir": str(out_dir)}

    for p in (spec_path, map_path):
        if not p.exists():
            result["error"] = f"missing input: {p}"
            print(json.dumps(result, ensure_ascii=False, indent=1))
            return 2
    if bin_path is None or not bin_path.exists():
        result["error"] = f"missing autoinfo binary: {bin_path or DEFAULT_AI / '.venv' / 'bin' / 'autoinfo'}"
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 2

    spec = yaml.safe_load(spec_path.read_text())
    cmap = yaml.safe_load(map_path.read_text())
    dims = {it["id"]: dim["key"] for dim in spec["report_demand"]["dimensions"] for it in dim["items"]}
    items = cmap.get("items") or {}

    missing = sorted(set(dims) - set(items))
    orphan = sorted(set(items) - set(dims))
    result["coverage"] = {"declared": len(dims), "mapped": len(items),
                          "missing": missing, "orphan": orphan}

    setup = ((cmap.get("harness") or {}).get("setup")) or []
    base_env = dict(os.environ)
    # the host interpreter's PYTHONPATH must not leak into the product venv
    # (a foreign `mcp` package shadows the product's and breaks `serve`)
    for _k in ("PYTHONPATH", "PYTHONHOME"):
        base_env.pop(_k, None)
    base_env["AUTOINFO_MCP_SURFACE"] = "full"
    proj, env, setup_log, setup_err = prepare_project(bin_path, setup, base_env,
                                                      max(args.cmd_timeout, 240), work_root)
    result["harness"] = {"project": str(proj), "setup": setup_log, "error": setup_err}
    if setup_err:
        result["items"] = {}
        result["counts"] = {"green": 0, "red": len(dims), "checked": 0}
        result["exit_ok"] = False
        (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else f"HARNESS FAIL: {setup_err}")
        return 2

    only = {s.strip() for s in args.only.split(",")} if args.only else None
    mcp = McpSession(bin_path, proj, env)
    if mcp.error:
        result["mcp_error"] = mcp.error

    per_item: dict[str, dict] = {}
    counts = {"green": 0, "red": 0, "env_gated": 0, "not_implemented": 0}
    try:
        for item_id in sorted(dims, key=lambda x: (x[0], int(x[1:]))):
            if only and item_id not in only:
                continue
            entry = items.get(item_id)
            rec = {"dim": dims[item_id], "status": None, "ok": False, "checks": [], "errors": []}
            if entry is None:
                rec["errors"].append("no command-map entry")
                per_item[item_id] = rec
                counts["red"] += 1
                continue
            status = entry.get("status")
            rec["status"] = status
            checks = entry.get("checks") or []
            if status in ("implemented", "env-gated"):
                counts["env_gated" if status == "env-gated" else "green"] += 0
                if not checks:
                    rec["errors"].append(f"status={status} but no checks")
                for idx, chk in enumerate(checks):
                    out = {"kind": "cli" if "cli" in chk else "tool", "stage": chk.get("stage"), "ok": False}
                    if "cli" in chk:
                        if chk.get("help"):
                            argv = [str(bin_path), *[str(a) for a in chk["cli"]], "--help"]
                        else:
                            argv = [str(bin_path), "--json", *[str(a) for a in chk["cli"]]]
                        r = run(argv, proj, env, args.cmd_timeout)
                        out.update({"argv": argv[2:], "rc": r["rc"], "elapsed": r["elapsed"]})
                        if chk.get("help"):
                            blob = (r["out"] or "") + (r["err"] or "")
                            miss = [e for e in chk.get("expect", []) if e not in blob]
                            out["expect_missing"] = miss
                            out["ok"] = r["rc"] == 0 and not miss
                            if not out["ok"]:
                                out["error"] = f"help check failed rc={r['rc']} missing={miss}"
                            out["evidence"] = (out_dir / f"{item_id}-{idx}-cli.json")
                            out["evidence"].write_text(blob)
                            rec["checks"].append(out)
                            if not out["ok"]:
                                rec["errors"].append(f"{out['kind']}#{idx}: {out.get('error')}")
                            continue
                        expect_rc = chk.get("expect_rc", 0)
                        if r["timeout"]:
                            out["error"] = f"timeout {args.cmd_timeout}s"
                        elif r["rc"] != expect_rc:
                            out["error"] = f"rc={r['rc']} expected {expect_rc}: {(r['err'] or r['out'])[-300:]}"
                        else:
                            try:
                                payload = json.loads(r["out"])
                            except json.JSONDecodeError:
                                out["error"] = f"stdout is not JSON: {r['out'][:200]!r}"
                                payload = None
                            if payload is not None:
                                blob = compact(payload)
                                miss = [e for e in chk.get("expect", []) if e not in blob]
                                out["expect_missing"] = miss
                                if miss:
                                    out["error"] = f"missing expect {miss}"
                                else:
                                    out["ok"] = True
                        out["evidence"] = (out_dir / f"{item_id}-{idx}-cli.json")
                        out["evidence"].write_text(r["out"] or r["err"])
                    else:
                        name = chk["tool"]
                        out["tool"] = name
                        if name not in mcp.tools:
                            out["error"] = f"tool not in live tools/list (n={len(mcp.tools)})"
                        else:
                            blob = compact(mcp.tools[name].get("inputSchema") or {})
                            need = chk.get("schema_contains") or []
                            miss = [e for e in need if e not in blob]
                            out["schema_missing"] = miss
                            if miss:
                                out["error"] = f"schema missing {miss}"
                            if chk.get("expect"):
                                r = mcp.call(name, chk.get("args") or {})
                                if not r["ok"]:
                                    out["error"] = r["error"]
                                else:
                                    cblob = compact(r["data"])
                                    miss2 = [e for e in chk["expect"] if e not in cblob]
                                    out["expect_missing"] = miss2
                                    if miss2:
                                        out["error"] = f"missing expect {miss2}"
                                    out["evidence"] = (out_dir / f"{item_id}-{idx}-tool.json")
                                    out["evidence"].write_text(json.dumps(r["data"], ensure_ascii=False, indent=1))
                            if "error" not in out:
                                out["ok"] = True
                        if "evidence" in out:
                            out["evidence"] = str(out["evidence"])
                    rec["checks"].append(out)
                    if not out["ok"]:
                        rec["errors"].append(f"{out['kind']}#{idx}: {out.get('error')}")
            elif status == "not-implemented":
                if checks:
                    rec["errors"].append("status=not-implemented but checks present")
                else:
                    rec["ok"] = True
            else:
                rec["errors"].append(f"unknown status {status!r}")

            if rec["status"] == "env-gated":
                counts["env_gated"] += 1
            elif rec["status"] == "not-implemented":
                counts["not_implemented"] += 1
            rec["ok"] = not rec["errors"]
            if rec["ok"] and rec["status"] in ("implemented", "env-gated"):
                counts["green"] += 1
            elif not rec["ok"]:
                counts["red"] += 1
            per_item[item_id] = rec
    finally:
        mcp.close()

    for rec in per_item.values():
        for chk in rec["checks"]:
            if isinstance(chk.get("evidence"), Path):
                chk["evidence"] = str(chk["evidence"])

    red_ids = [k for k, v in per_item.items() if not v["ok"]]
    result["items"] = per_item
    result["counts"] = counts
    result["red"] = red_ids
    result["exit_ok"] = not red_ids and not (missing or orphan) and not mcp.error
    result["mcp_tool_count"] = len(mcp.tools)
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))

    if args.json:
        print(json.dumps({k: v for k, v in result.items() if k != "items"}, ensure_ascii=False, indent=1))
    else:
        print(f"mapped {len(items)}/{len(dims)} items; "
              f"green {counts['green']} / env-gated {counts['env_gated']} / "
              f"not-implemented {counts['not_implemented']} / red {counts['red']}")
        for i in red_ids:
            print(f"  RED {i}: {'; '.join(per_item[i]['errors'])[:300]}")
    return 0 if result["exit_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
