#!/usr/bin/env python3
"""Run every case in tests/capability_map.yaml and decide pass per capability.

Why a runner instead of "just run pytest":
  the map answers a question pytest cannot — *which promise* a failing test
  breaks. This walks capability → case → command, runs the command, parses the
  pytest summary, and checks the row's assertion (min_passed / exit code).

Exit codes are the contract for agents: 0 = every capability verified,
1 = at least one capability unverified, 2 = the map itself is unusable.

Usage:
    python scripts/capability_map.py                 # run all, human table
    python scripts/capability_map.py --json out.json # + machine-readable result
    python scripts/capability_map.py --only cli-help-contract
    python scripts/capability_map.py --list          # print the map, run nothing
    python scripts/capability_map.py --dry-run       # print commands, run nothing

The runner deliberately shells out (`{python} -m pytest ...`) rather than
importing the tests: a capability is verified exactly the way a stranger would
verify it, from the repo root, with no conftest magic of our own.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAP_PATH = ROOT / "tests" / "capability_map.yaml"

_SUMMARY = re.compile(r"(\d+) (passed|failed|skipped|error|errors)")


def _counts(output: str) -> dict[str, int]:
    """pytest prints '12 passed, 1 skipped in 0.3s'; take the last such block."""
    tail = output[-4000:]
    counts: dict[str, int] = {}
    for num, word in _SUMMARY.findall(tail):
        key = "error" if word.startswith("error") else word
        counts[key] = max(counts.get(key, 0), int(num))
    return counts


def _run(case: dict, dry_run: bool) -> dict:
    target = case["test"].rstrip("/")
    cmd = [sys.executable, "-m", "pytest", target, "-q", "--no-header", "-p", "no:cacheprovider"]
    if dry_run:
        return {"command": " ".join(cmd), "exit": None, "counts": {}, "tail": ""}
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=3600)
    output = proc.stdout + proc.stderr
    return {
        "command": " ".join(cmd),
        "exit": proc.returncode,
        "counts": _counts(output),
        "tail": output.strip().splitlines()[-1] if output.strip() else "",
    }


def _judge(case: dict, result: dict) -> tuple[bool, str]:
    if result["exit"] is None:
        return True, "dry-run"
    if result["exit"] != 0:
        return False, f"exit={result['exit']} ({result['tail'][:120]})"
    passed = result["counts"].get("passed", 0)
    floor = int(case.get("assert", {}).get("min_passed", 1))
    if passed < floor:
        return False, f"passed={passed} < min_passed={floor}"
    failed = result["counts"].get("failed", 0)
    if failed:
        return False, f"failed={failed}"
    return True, f"passed={passed}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", metavar="PATH", help="write the full result as JSON")
    ap.add_argument("--only", metavar="ID", action="append", help="run one capability id (repeatable)")
    ap.add_argument("--list", action="store_true", help="print the map, run nothing")
    ap.add_argument("--dry-run", action="store_true", help="print commands, run nothing")
    args = ap.parse_args(argv)

    if not MAP_PATH.exists():
        print(f"ERR: {MAP_PATH} not found", file=sys.stderr)
        return 2
    doc = yaml.safe_load(MAP_PATH.read_text(encoding="utf-8")) or {}
    caps = doc.get("capabilities") or []
    if not caps:
        print(f"ERR: {MAP_PATH} has no capabilities", file=sys.stderr)
        return 2

    if args.only:
        caps = [c for c in caps if c["id"] in args.only]
        if not caps:
            print(f"ERR: no capability matched {args.only}", file=sys.stderr)
            return 2

    if args.list:
        for cap in caps:
            print(f"{cap['id']:<28} {cap['owner']:<20} {cap['capability']}")
        return 0

    results: list[dict] = []
    unverified = 0
    total_passed = 0

    for cap in caps:
        for case in cap["cases"]:
            run = _run(case, args.dry_run)
            ok, why = _judge(case, run)
            total_passed += run["counts"].get("passed", 0)
            if not ok:
                unverified += 1
            results.append(
                {
                    "capability": cap["id"],
                    "owner": cap["owner"],
                    "promise": cap["capability"],
                    "test": case["test"],
                    "command": run["command"],
                    "exit": run["exit"],
                    "counts": run["counts"],
                    "verified": ok,
                    "detail": why,
                }
            )
            mark = "PASS" if ok else "FAIL"
            print(f"[{mark}] {cap['id']:<28} {case['test']:<55} {why}")

    print()
    print(f"capabilities: {len(caps)}   cases: {len(results)}   unverified: {unverified}   pytest passed: {total_passed}")
    if unverified:
        print("UNVERIFIED:", ", ".join(r["capability"] for r in results if not r["verified"]))

    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {
                    "capabilities": len(caps),
                    "cases": len(results),
                    "unverified": unverified,
                    "pytest_passed": total_passed,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    return 0 if unverified == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
