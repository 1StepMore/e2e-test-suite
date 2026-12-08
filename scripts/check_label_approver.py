#!/usr/bin/env python3
"""Resolve whether ``governance-approved`` was actually set by the repo owner.

Why this exists (issue: governance gap found while unblocking automation):

Layer 1 of ``check_governance_paths.py`` treats the presence of the
``governance-approved`` label as owner approval. But the label is just state on
an issue — *anyone* with write access, including automation acting through an
App token, can add it. The gate therefore accepted a label it could add itself:
the judge was signing its own exam paper.

This resolves the **actor** from the issue timeline (every ``labeled`` /
``unlabeled`` event carries one) and reports approval only when

  1. the *last* label event for that label is ``labeled`` (nobody removed it
     afterwards), and
  2. that event's actor is the configured owner account.

Output is written as ``GITHUB_OUTPUT`` lines (``key=value``), and it never
fails the build by itself — a missing/failed lookup means "not approved", which
falls through to the semantic layer (R1–R9) instead of a silent pass.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Iterable
from typing import Any


def resolve_approval(
    events: Iterable[dict[str, Any]], label: str, owner: str
) -> tuple[bool, str]:
    """Return ``(approved, reason)`` for *label* given timeline *events*."""
    last_event: str | None = None
    last_actor: str | None = None

    for event in events:
        kind = event.get("event")
        if kind not in ("labeled", "unlabeled"):
            continue
        if ((event.get("label") or {}).get("name")) != label:
            continue
        last_event = kind
        last_actor = ((event.get("actor") or {}).get("login")) or None

    if last_event is None:
        return False, f"no `{label}` events on this PR"
    if last_event == "unlabeled":
        return False, f"`{label}` was removed last by {last_actor or 'unknown'}"
    if last_actor != owner:
        return False, f"`{label}` was added by {last_actor or 'unknown'}, not by {owner}"
    return True, f"`{label}` added and still present, by {owner}"


def fetch_timeline(repo: str, pr: int, token: str | None = None) -> list[dict[str, Any]]:
    """Fetch the PR's issue timeline via the ``gh`` CLI."""
    cmd = [
        "gh",
        "api",
        f"repos/{repo}/issues/{pr}/timeline",
        "--paginate",
        "-H",
        "Accept: application/vnd.github+json",
    ]
    env = None
    if token:
        import os

        env = {**os.environ, "GH_TOKEN": token}
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"timeline lookup failed: {proc.stderr.strip()[:400]}")
    # --paginate concatenates arrays; normalise into one list.
    text = proc.stdout.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Concatenated JSON arrays from pagination.
        parsed = []
        decoder = json.JSONDecoder()
        idx = 0
        while idx < len(text):
            while idx < len(text) and text[idx] in " \n\r\t":
                idx += 1
            if idx >= len(text):
                break
            obj, end = decoder.raw_decode(text, idx)
            if isinstance(obj, list):
                parsed.extend(obj)
            else:
                parsed.append(obj)
            idx = end
    return parsed if isinstance(parsed, list) else [parsed]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--label", default="governance-approved")
    ap.add_argument("--owner", required=True, help="login whose label counts as approval")
    ap.add_argument("--timeline-json", help="read events from a file instead of the API (tests)")
    args = ap.parse_args(argv)

    try:
        if args.timeline_json:
            events = json.loads(open(args.timeline_json, encoding="utf-8").read())
        else:
            events = fetch_timeline(args.repo, args.pr)
        approved, reason = resolve_approval(events, args.label, args.owner)
    except Exception as exc:  # noqa: BLE001 - never turn a lookup failure into a pass
        approved, reason = False, f"lookup failed ({type(exc).__name__}): {exc}"

    print(f"approved={'true' if approved else 'false'}")
    print(f"reason={reason}")
    print(f"[governance] effective approval: {approved} — {reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
