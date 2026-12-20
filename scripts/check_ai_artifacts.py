#!/usr/bin/env python3
"""Verify ai-L4: AutoInfo's report/tutorial artifacts are real L3 output (not KB fallback).

What "real" means here (four checks, all on the artifact itself — never on the
matrix's own claim alone):

1. the cell reached ``L3`` in ``matrix.json``;
2. ``provenance`` / ``kb_fallback_reasons`` carry no synthesis-failure marker
   (a fallback that dresses up as L3 is the exact defect #1076/#1082 fixed);
3. the artifact opens and is long enough to be a report (not an empty shell);
4. the artifact carries the section headings the product promises, and does not
   contain the "no curated items" fallback sentence.

Exit codes: 0 = every cell real; 1 = at least one cell degraded/defective;
127 = no LLM key, so L4 cannot be judged here (demo_readiness reports ⛔).

Usage::

    python3 scripts/check_ai_artifacts.py --json --out-dir /tmp/ail4
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from _venvbin import resolve_bin

WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_AI = WORKSPACE / "AutoInfo"

# Matched against VALUES only. Two traps this list avoids:
# - ``kb_fallback_reasons`` is a KEY name, so matching it against a dumped dict
#   flags every healthy row (the key exists with a null value);
# - a bare "fallback" substring also hits legitimate prose, so require the
#   concrete provenance markers the product actually emits.
FALLBACK_MARKERS = (
    "kb_fallback",
    "synthesis_empty",
    "no_json_after_retry",
    "tutorial_llm_unusable",
    "report_synthesis_empty",
    "report_synthesis_deterministic",
)
FALLBACK_LLM_STATUS = ("fallback", "deterministic", "kb")
EMPTY_SHELL_MARKERS = (
    "no curated items yet",
    "no sources for this edition",
)

# Per-cell expectations: headings that must appear in a real artifact.
CELL_HEADINGS = {
    "report:markdown": ("executive summary", "key findings"),
    "tutorial:markdown": ("objective",),
}


def run(cmd, cwd, env, timeout):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
        return {"rc": p.returncode, "out": p.stdout, "err": p.stderr, "secs": round(time.time() - t0, 1)}
    except subprocess.TimeoutExpired as e:
        return {"rc": 124, "out": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "err": f"timeout {timeout}s", "secs": round(time.time() - t0, 1)}


def llm_configured(repo: Path) -> tuple[bool, str]:
    """Is an LLM channel configured for the product itself?

    The product reads ``~/.autoinfo/config.yaml`` (``llm.provider/model/api_key/
    base_url``) — a local OpenAI-compatible bridge needs NO env var at all, so
    checking only for ``*_API_KEY`` produced a false "no key" on this machine.
    Returns (configured, reason).
    """
    cfg = Path.home() / ".autoinfo" / "config.yaml"
    if cfg.is_file():
        try:
            data = yaml.safe_load(cfg.read_text()) or {}
        except Exception as e:  # noqa: BLE001
            return False, f"config.yaml unreadable: {e}"
        llm = data.get("llm") or {}
        key, base = str(llm.get("api_key") or "").strip(), str(llm.get("base_url") or "").strip()
        if key and (base or llm.get("provider")):
            if base:
                # A slow first response is normal for a local proxy bridge (its
                # /models call fans out upstream), so give it room and treat only
                # a hard connection failure as "unusable" — a timeout must not
                # downgrade the whole cell to ⛔ and hide a real product red.
                try:
                    with urllib.request.urlopen(base.rstrip("/") + "/models", timeout=10) as r:
                        if r.status >= 500:
                            return False, f"LLM bridge {base} answered {r.status}"
                except (urllib.error.URLError, ConnectionError) as e:
                    if isinstance(e, urllib.error.URLError) and not isinstance(
                        getattr(e, "reason", None), ConnectionRefusedError
                    ):
                        return True, f"config.yaml llm.base_url={base} (probe inconclusive: {type(e).__name__})"
                    return False, f"LLM bridge {base} unreachable: {type(e).__name__}"
                except Exception as e:  # noqa: BLE001
                    return True, f"config.yaml llm.base_url={base} (probe inconclusive: {type(e).__name__})"
            return True, f"config.yaml llm.provider={llm.get('provider')} base_url={base or '-'}"
    env_file = Path.home() / ".autoinfo" / ".env"
    text = env_file.read_text(errors="replace") if env_file.is_file() else ""
    for var in ("AUTOINFO_LLM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        if os.environ.get(var):
            return True, f"env {var}"
        if re.search(rf"^{var}\s*=\s*\S+", text, re.M):
            return True, f".env {var}"
    return False, "no llm.* in ~/.autoinfo/config.yaml and no *_API_KEY in env"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--autoinfo-repo", default=str(DEFAULT_AI))
    ap.add_argument("--domains", default="medical-research")
    ap.add_argument("--cells", default="report:markdown,tutorial:markdown")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument(
        "--reuse-matrix",
        default=None,
        help="evaluate an existing capability_matrix --out dir instead of generating (no LLM needed)",
    )
    args = ap.parse_args()

    repo = Path(args.autoinfo_repo)
    venv_py = resolve_bin(repo, "python")
    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="ai-l4-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {"schema": "ai-artifacts/v1", "repo": str(repo), "cells": {}, "red": []}

    if venv_py is None:
        result["error"] = f"missing product venv python: {repo / '.venv' / 'bin' / 'python'}"
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 127
    configured, why = llm_configured(repo)
    result["llm"] = why
    if not configured and args.reuse_matrix is None:
        result["error"] = f"LLM channel unusable ({why}) — ai-L4 cannot be judged here"
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 127

    env = dict(os.environ)
    for var in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP"):
        env.pop(var, None)
    env.setdefault("NO_COLOR", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    matrix_out = Path(args.reuse_matrix).expanduser() if args.reuse_matrix else out_dir / "matrix"
    reuse = args.reuse_matrix is not None
    if not reuse:
        matrix_out = out_dir / "matrix"
    only_args = []
    for cell in [c for c in args.cells.split(",") if c]:
        only_args += ["--only", cell]
    if not reuse:
        cmd = [str(venv_py), "scripts/capability_matrix.py",
               "--domains", args.domains, *only_args, "--out", str(matrix_out), "--force"]
        r = run(cmd, repo, env, args.timeout)
        (out_dir / "matrix-run.log").write_text((r["out"] or "") + (r["err"] or ""))
        result["matrix_run"] = {"rc": r["rc"], "secs": r["secs"], "argv": cmd[1:]}
        # Keep the last part of the run's stderr INSIDE the JSON: demo_readiness
        # copies only this JSON out of the cell's temp dir, so without it every
        # red cell loses the model's own explanation and can only be re-diagnosed
        # by re-running the paid LLM path.
        tail = (r["err"] or r["out"] or "")[-4000:]
        if tail:
            result["stderr_tail"] = tail
        if r["rc"] not in (0, 1):
            result["red"].append(f"capability_matrix rc={r['rc']}")
            (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
            print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else f"RED matrix run rc={r['rc']}")
            return 1
        # rc=1 means "some cell did not reach its target level" — that is a
        # per-cell finding, not a tool failure, so keep going and read the rows.
        result["matrix_rc"] = r["rc"]
    else:
        result["matrix_rc"] = "reused"
        result["reused_from"] = str(matrix_out)

    mj = matrix_out / "matrix.json"
    if not mj.exists():
        result["red"].append("matrix.json missing")
        (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else "RED matrix.json missing")
        return 1
    matrix = json.loads(mj.read_text())
    rows = matrix.get("rows") or []

    for row in rows:
        cell = f"{row.get('product')}:{row.get('format')}"
        rec = {
            "domain": row.get("domain"),
            "reached": row.get("reached"),
            "provenance": row.get("provenance"),
            "artifact": row.get("artifact") or row.get("output_path"),
            "checks": {},
        }
        # 1. verdict
        rec["checks"]["reached_l3"] = row.get("reached") == "L3"
        if not rec["checks"]["reached_l3"]:
            result["red"].append(f"{cell}@{rec['domain']} reached={row.get('reached')}")
        # 2. provenance
        prov_text = str(row.get("provenance") or "").lower()
        reasons = row.get("kb_fallback_reasons") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        reason_text = " ".join(str(x) for x in reasons).lower()
        llm_status = str(row.get("llm_status") or "").lower()
        hit = [m for m in FALLBACK_MARKERS if m in prov_text or m in reason_text]
        rec["checks"]["no_fallback"] = not hit and llm_status not in FALLBACK_LLM_STATUS
        prov = f"provenance={prov_text!r} reasons={reason_text!r} llm_status={llm_status!r}"
        if not rec["checks"]["no_fallback"]:
            result["red"].append(f"{cell}@{rec['domain']} provenance shows fallback: {prov[:160]}")
        # 3./4. artifact
        art = rec["artifact"]
        path = None
        if art:
            cand = Path(art)
            if cand.is_absolute():
                path = cand if cand.exists() else None
            else:
                # capability_matrix records artifact paths relative to the
                # PRODUCT repo (outputs/…), not to its own --out dir.
                for base in (matrix_out, repo, matrix_out.parent):
                    probe = base / cand
                    if probe.exists():
                        path = probe
                        break
                else:
                    alt = list(matrix_out.rglob(cand.name))
                    path = alt[0] if alt else None
            path = path if path and path.exists() else None
        if path and path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
            low = text.lower()
            rec["artifact_bytes"] = len(text.encode())
            rec["artifact_path"] = str(path)
            rec["checks"]["not_empty_shell"] = len(text) > 1500 and not any(m in low for m in EMPTY_SHELL_MARKERS)
            need = CELL_HEADINGS.get(cell, ())
            rec["checks"]["headings"] = all(h in low for h in need)
            if not rec["checks"]["not_empty_shell"]:
                result["red"].append(f"{cell}@{rec['domain']} artifact looks like an empty shell ({len(text)} chars)")
            if not rec["checks"]["headings"]:
                result["red"].append(f"{cell}@{rec['domain']} artifact missing headings {need}")
        else:
            rec["checks"]["artifact_found"] = False
            result["red"].append(f"{cell}@{rec['domain']} artifact not found ({art!r})")
        rec["ok"] = all(rec["checks"].values())
        result["cells"][f"{cell}@{rec['domain']}"] = rec

    result["ok"] = not result["red"]
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        for k, v in result["cells"].items():
            print(f"{k}: reached={v['reached']} bytes={v.get('artifact_bytes')} ok={v['ok']}")
        for x in result["red"]:
            print(f"  RED {x}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
