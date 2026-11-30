#!/usr/bin/env python3
"""Publish a LOW-RISK governance verdict as a PR comment (issue #475).

The gate itself only needs to decide; the evidence must be *visible*, otherwise
"auto-allowed" is indistinguishable from "nobody looked". This posts (or
updates) one comment per PR with the verdict, so a reviewer can reproduce it.

Usage::

    publish_governance_evidence.py --verdict /tmp/verdict.json --repo o/r --pr 12

No-op when the verdict is not ``low-risk``. Requires ``GH_TOKEN`` with
``pull-requests: write``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

MARKER = "<!-- governance-gate-low-risk -->"


def _body(verdict: dict) -> str:
    files = verdict.get("files", [])
    paths = ", ".join(f"`{entry['path']}`" for entry in files) or "—"
    lines = sum(entry.get("changed_lines", 0) for entry in files)
    rules = "; ".join(verdict.get("judged", []))
    base = verdict.get("base_ref", "<base>")
    return f"""{MARKER}
**治理门禁：LOW-RISK（自动放行，无需 owner 标签）**

| 项 | 值 |
|:--|:--|
| base ref | `{base}` |
| 文件 | {paths} |
| 改动行数 | {lines} |
| 判据 | {rules} |

复现：`python3 scripts/check_governance_paths.py --files <(git diff --name-only {base}...HEAD) --base-ref {base} --json`

需要 owner 批准？加 `governance-approved` 标签（仅 owner 可加）。
"""


def _gh(*args: str, payload: dict | None = None) -> str:
    result = subprocess.run(
        ["gh", *args],
        input=json.dumps(payload) if payload else None,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        sys.exit(f"gh {' '.join(args)} failed: {result.stderr.strip()[:400]}")
    return result.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verdict", required=True, help="JSON verdict from the gate")
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", required=True, help="pull request number")
    args = parser.parse_args(argv)

    verdict = json.loads(Path(args.verdict).read_text(encoding="utf-8"))
    if verdict.get("level") != "low-risk":
        print(f"no comment: level={verdict.get('level')}")
        return 0

    existing = _gh(
        "api",
        f"repos/{args.repo}/issues/{args.pr}/comments",
        "--jq",
        f'[.[] | select(.body | contains("{MARKER}")) | .id] | first',
    )
    if existing and existing != "null":
        _gh("api", f"repos/{args.repo}/issues/comments/{existing}", "-X", "PATCH",
            "--input", "-", payload={"body": _body(verdict)})
        print(f"updated comment {existing}")
    else:
        _gh("api", f"repos/{args.repo}/issues/{args.pr}/comments", "-X", "POST",
            "--input", "-", payload={"body": _body(verdict)})
        print("created comment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
