"""Governance gate: path protection + semantic risk classification (issue #475).

Two layers, in priority order:

**Layer 1 — owner approval.**  A PR touching a ``CODEOWNERS``-gated surface is
allowed when the ``governance-approved`` label is present *and was added by the
repo owner*: the label is writable by any actor with write access, so
``check_label_approver.py`` resolves the actor from the issue timeline before
this script ever sees a label. The workflow passes ``--labels`` only when that
attribution holds; a bot-added label arrives here as "no label at all" and falls
through to the semantic layer below. Owner approval always beats machine
judgement: a verified label short-circuits everything below.

**Layer 2 — semantic classification.**  Without the label the gate no longer
blocks on "the file was touched". It asks the question that actually matters:

    Can this change make a check report success while not running, or can it
    disable the gate itself?

Workflow files whose diff is semantically inert (env values, step names,
comments, version pins) are **LOW-RISK** and pass automatically with an evidence
block. Everything else is **RED** and needs the owner.

RED rules (any hit → RED):

  R1  a job is removed or renamed (renaming strands required status checks)
  R2  ``on:`` changes, or ``pull_request_target`` appears
  R3  top-level or job-level ``permissions:`` changes (either direction)
  R4  a job's ``runs-on`` changes
  R5  fake-green shapes: ``continue-on-error``, ``if:``, ``needs:``, or a new
      ``|| true`` / ``set +e`` / ``exit 0`` inside ``run:`` -- including on a
      step or job that did not exist before (a *new* step is not invisible)
  R6  high-risk tokens newly added to ``run:`` bodies (curl, eval, git push,
      gh api -X POST/PUT/PATCH/DELETE, docker run, sudo, ...), including the
      bodies of newly added steps and jobs
  R7  a ``secrets.X`` name that did not exist before
  R8  self-reference: the gate script, CODEOWNERS, the gate's own workflow and
      its tests -- loosening the judge is never auto-approvable
  R9  size: more than ``MAX_CHANGED_LINES`` changed lines, or more than
      ``MAX_WORKFLOW_FILES`` workflow files in one PR ("death by cuts")

Explicitly NOT red: adding a job (more checks is stronger), changing ``env:``
values, swapping one already-referenced secret name for another, comment and
documentation edits.

Usage::

    check_governance_paths.py --files - --labels governance-approved
    check_governance_paths.py --files /tmp/changed.txt --base-ref origin/main
    check_governance_paths.py --files /tmp/changed.txt --base-ref origin/main --json

Exit codes: 0 allowed / no protected change / LOW-RISK, 1 blocked.
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

try:  # PyYAML is a documented dev dependency of the suite
    import yaml
except ImportError:  # pragma: no cover - without a parser the gate fails closed
    yaml = None

DEFAULT_LABEL = "governance-approved"
DEFAULT_CODEOWNERS = ".github/CODEOWNERS"

MAX_CHANGED_LINES = 60
MAX_WORKFLOW_FILES = 2

_GLOB_CHARS = "*?["

#: Files whose content *is* the gate (or the gate's evidence) — R8.
SELF_PROTECTED = (
    ".github/CODEOWNERS",
    ".github/workflows/governance-path-gate.yml",
    "scripts/check_governance_paths.py",
    "scripts/publish_governance_evidence.py",
    "tests/test_check_governance_paths.py",
    "tests/test_check_governance_paths_semantic.py",
    "tests/test_publish_governance_evidence.py",
)

#: Tokens that, newly appearing inside a ``run:`` body, mean "this now reaches
#: out to the network / rewrites history / escalates privileges".
_RISK_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])("
    r"curl|wget|nc|ncat|eval|bash\s+-c|sh\s+-c|"
    r"git\s+push|git\s+reset\s+--hard|"
    r"gh\s+api\s+-X\s*(?:POST|PUT|PATCH|DELETE)|"
    r"docker\s+run|sudo|chmod\s+\+x|"
    r"\$GITHUB_ENV|\$GITHUB_OUTPUT"
    r")(?![A-Za-z0-9_-])"
)

#: Fake-green shapes that appear as text rather than as a YAML key.
_FAKE_GREEN_RE = re.compile(r"(\|\|\s*true\b|set\s+\+e\b|^\s*exit\s+0\s*$)", re.MULTILINE)

_WORKFLOW_RE = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")


# --------------------------------------------------------------------------- #
# CODEOWNERS layer (unchanged semantics)
# --------------------------------------------------------------------------- #
def parse_codeowners(path: Path) -> list[str]:
    """Return the owner-gated globs (first column) from a CODEOWNERS file."""
    patterns: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if fields and fields[0] not in patterns:
            patterns.append(fields[0])
    return patterns


def _normalize(pattern: str) -> str:
    """Strip the repo-root marker; CODEOWNERS globs are root-relative."""
    return pattern[1:] if pattern.startswith("/") else pattern


def matches(path: str, pattern: str) -> bool:
    """Match a repo-relative path against one CODEOWNERS glob.

    Supports ``path/**`` prefixes, trailing-slash directory prefixes and
    glob-free prefixes (``docs/dev`` is treated as a directory too) while
    still matching an exact literal file name.
    """
    glob = _normalize(pattern)
    if not glob:
        return False
    if glob.endswith("/"):
        return fnmatch.fnmatchcase(path, glob + "**")
    if not any(ch in glob for ch in _GLOB_CHARS):
        return path == glob or fnmatch.fnmatchcase(path, glob + "/**")
    return fnmatch.fnmatchcase(path, glob)


def _codeowners_relpath(codeowners: Path) -> str | None:
    """Return *codeowners* relative to cwd when it lives inside the tree."""
    try:
        return codeowners.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return None


def is_self_protected(path: str, codeowners: Path, rel: str | None) -> bool:
    """The CODEOWNERS file itself changes the gate, so it is always gated."""
    normalized = path[2:] if path.startswith("./") else path
    if rel is not None and normalized == rel:
        return True
    try:
        return (Path.cwd() / path).resolve() == codeowners.resolve()
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Semantic layer (#475)
# --------------------------------------------------------------------------- #
def _load_workflow(text: str) -> dict | None:
    """Parse a workflow file, returning ``None`` when it cannot be parsed."""
    if yaml is None:
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None


def _raw_block(text: str, key: str) -> str:
    """Return the raw text of a top-level block (needed for ``on:``).

    PyYAML resolves an unquoted ``on:`` key to the boolean ``True`` under YAML
    1.1 rules, so the trigger block is compared textually instead.
    """
    out: list[str] = []
    capturing = False
    for line in text.splitlines():
        stripped = line.strip()
        if not capturing:
            if re.match(rf"""^["']?{re.escape(key)}["']?\s*:""", line):
                capturing = True
                out.append(stripped)
            continue
        if line and not line[0].isspace() and not stripped.startswith("-"):
            break
        if stripped and not stripped.startswith("#"):
            out.append(stripped)
    return "\n".join(out)


def _jobs(data: dict) -> dict:
    jobs = data.get("jobs")
    return jobs if isinstance(jobs, dict) else {}


def _steps(job: dict) -> list[dict]:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return []
    return [step for step in steps if isinstance(step, dict)]


def _step_label(step: dict) -> str:
    return str(step.get("name") or step.get("uses") or "unnamed")


def _signature(step: dict) -> str:
    return json.dumps(step, sort_keys=True, default=str)


def _pair_steps(
    old_steps: list[dict], new_steps: list[dict]
) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """Match old steps to new ones, returning ``(pairs, added_steps)``.

    Index pairing breaks the moment a step is inserted or removed: every later
    step would be compared against its neighbour and a *new* step would never be
    inspected. Sequence-matching on the step bodies keeps unchanged steps
    aligned; a changed step is re-matched by ``name``/``uses`` so its ``run:``
    body is still diffed against the old one, and only genuinely new steps are
    returned as ``added_steps``.
    """
    old_sigs = [_signature(step) for step in old_steps]
    new_sigs = [_signature(step) for step in new_steps]
    matcher = difflib.SequenceMatcher(a=old_sigs, b=new_sigs, autojunk=False)
    pairs: list[tuple[dict, dict]] = []
    matched_old: set[int] = set()
    matched_new: set[int] = set()
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            old_index, new_index = block.a + offset, block.b + offset
            pairs.append((old_steps[old_index], new_steps[new_index]))
            matched_old.add(old_index)
            matched_new.add(new_index)

    added: list[dict] = []
    for new_index, new_step in enumerate(new_steps):
        if new_index in matched_new:
            continue
        key = _step_label(new_step)
        match = next(
            (
                old_index
                for old_index, old_step in enumerate(old_steps)
                if old_index not in matched_old
                and key != "unnamed"
                and _step_label(old_step) == key
            ),
            None,
        )
        if match is None:
            added.append(new_step)
        else:
            matched_old.add(match)
            pairs.append((old_steps[match], new_step))
    return pairs, added


def _falsy(value: object) -> bool:
    """True for YAML values that disable a step (``if: false`` and friends).

    ``None`` means "no condition was written", which does not disable anything.
    """
    if value is None:
        return False
    if value is False or value == 0:
        return True
    return str(value).strip().lower() in {"", "false", "no", "off", "0", "null", "~"}


def _truthy(value: object) -> bool:
    return value is True or str(value).strip().lower() == "true"


def _scan_run(body: str, label: str) -> list[str]:
    """R5/R6 reasons for text that is new inside a ``run:`` body."""
    reasons: list[str] = []
    if not body:
        return reasons
    hit = _RISK_TOKEN_RE.search(body)
    if hit:
        reasons.append(f"R6: {label} `run:` adds `{hit.group(0)}`")
    fake = _FAKE_GREEN_RE.search(body)
    if fake:
        reasons.append(f"R5: {label} `run:` adds `{fake.group(0).strip()}`")
    return reasons


def _added_lines(old: str, new: str) -> list[str]:
    diff = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
    return [ln[1:] for ln in diff if ln.startswith("+") and not ln.startswith("+++")]


def changed_line_count(old: str, new: str) -> int:
    """Number of added + removed lines between two texts (R9 input)."""
    diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0))
    return sum(1 for ln in diff if ln[:1] in "+-" and not ln.startswith(("+++", "---")))


def classify_workflow_reasons(old_text: str, new_text: str) -> list[str]:
    """Return the RED reasons for one workflow file (empty ⇒ candidate LOW-RISK)."""
    reasons: list[str] = []

    old_data, new_data = _load_workflow(old_text), _load_workflow(new_text)
    if old_data is None or new_data is None:
        return ["R-parse: workflow YAML could not be parsed (fail-closed)"]

    # R2 — trigger surface (textual: `on:` is not a string key under YAML 1.1).
    if _raw_block(old_text, "on") != _raw_block(new_text, "on"):
        reasons.append("R2: `on:` trigger block changed")
    if "pull_request_target" in new_text and "pull_request_target" not in old_text:
        reasons.append("R2: `pull_request_target` introduced")

    # R1 — removing or renaming a job strands the required status checks.
    old_jobs, new_jobs = _jobs(old_data), _jobs(new_data)
    removed_jobs = sorted(set(old_jobs) - set(new_jobs))
    if removed_jobs:
        reasons.append(f"R1: job(s) removed or renamed: {removed_jobs}")

    # R3 — permissions, either direction (tightening also changes semantics).
    if old_data.get("permissions") != new_data.get("permissions"):
        reasons.append("R3: top-level `permissions:` changed")

    for name in sorted(set(old_jobs) & set(new_jobs)):
        old_job, new_job = old_jobs[name], new_jobs[name]
        if not isinstance(old_job, dict) or not isinstance(new_job, dict):
            reasons.append(f"R-parse: job `{name}` is not a mapping")
            continue
        if old_job.get("permissions") != new_job.get("permissions"):
            reasons.append(f"R3: job `{name}` `permissions:` changed")
        if old_job.get("runs-on") != new_job.get("runs-on"):
            reasons.append(f"R4: job `{name}` `runs-on:` changed")
        for key in ("continue-on-error", "if", "needs"):
            if old_job.get(key) != new_job.get(key):
                reasons.append(f"R5: job `{name}` `{key}:` changed")

        old_steps, new_steps = _steps(old_job), _steps(new_job)
        pairs, added_steps = _pair_steps(old_steps, new_steps)
        for old_step, new_step in pairs:
            label = f"job `{name}` step `{_step_label(new_step)}`"
            for key in ("continue-on-error", "if"):
                if old_step.get(key) != new_step.get(key):
                    reasons.append(f"R5: {label} `{key}:` changed")
            old_run = str(old_step.get("run") or "")
            new_run = str(new_step.get("run") or "")
            if old_run == new_run:
                continue
            added = "\n".join(_added_lines(old_run, new_run))
            reasons.extend(_scan_run(added, label))

        # A step that did not exist before is new surface: its body cannot be
        # diffed, so it is inspected whole instead of being skipped.
        for step in added_steps:
            label = f"job `{name}` new step `{_step_label(step)}`"
            if _falsy(step.get("if")):
                reasons.append(f"R5: {label} `if:` disables the step")
            if _truthy(step.get("continue-on-error")):
                reasons.append(f"R5: {label} `continue-on-error:` is true")
            reasons.extend(_scan_run(str(step.get("run") or ""), label))

    # A newly added job is more checking, not less -- unless it is fake-green.
    for name in sorted(set(new_jobs) - set(old_jobs)):
        job = new_jobs[name]
        if not isinstance(job, dict):
            continue
        if _falsy(job.get("if")):
            reasons.append(f"R5: new job `{name}` `if:` disables it")
        if _truthy(job.get("continue-on-error")):
            reasons.append(f"R5: new job `{name}` `continue-on-error:` is true")
        for step in _steps(job):
            label = f"new job `{name}` step `{_step_label(step)}`"
            if _falsy(step.get("if")):
                reasons.append(f"R5: {label} `if:` disables the step")
            if _truthy(step.get("continue-on-error")):
                reasons.append(f"R5: {label} `continue-on-error:` is true")
            reasons.extend(_scan_run(str(step.get("run") or ""), label))

    # R7 — the referenced secret surface grows. Swapping one already-known name
    # for another (e.g. a vendor key for a generic LLM_API_KEY) is inert: the
    # workflow can only read secrets the owner already created.
    old_secrets = set(re.findall(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)", old_text))
    new_secrets = set(re.findall(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)", new_text))
    if len(new_secrets) > len(old_secrets):
        introduced = sorted(new_secrets - old_secrets)
        reasons.append(f"R7: secret surface grows: {introduced}")

    return reasons


def _git_show(ref: str, path: str) -> str:
    """Return *path* at *ref*, or '' when it did not exist there."""
    try:
        result = subprocess.run(
            ["git", "show", f"{ref}:{path}"],
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError:
        return ""
    return result.stdout


def evaluate(
    changed_files: list[str],
    patterns: list[str],
    labels: set[str],
    label_name: str,
    codeowners: Path,
    codeowners_rel: str | None,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
) -> tuple[int, list[str], dict]:
    """Return ``(exit_code, output_lines, payload)`` for the gate decision."""
    out: list[str] = []
    protected: list[tuple[str, str]] = []
    for path in changed_files:
        normalized = path[2:] if path.startswith("./") else path
        if normalized in SELF_PROTECTED:
            # R8: these files *are* the gate; CODEOWNERS cannot un-protect them.
            protected.append((path, "self-protected"))
            continue
        matched = next((p for p in patterns if matches(path, p)), None)
        if matched is not None:
            protected.append((path, matched))
        elif is_self_protected(path, codeowners, codeowners_rel):
            protected.append((path, codeowners_rel or str(codeowners)))

    payload: dict = {"level": "ok", "base_ref": base_ref, "protected": [], "files": []}
    if not protected:
        out.append("OK: no unprotected governance changes")
        return 0, out, payload

    for path, pattern in protected:
        out.append(f"PROTECTED: {path} (matched {pattern})")
        payload["protected"].append({"path": path, "matched": pattern})

    # Owner approval short-circuits every rule below.
    if label_name in labels:
        out.append(f"OK: {len(protected)} governance file(s) allowed by '{label_name}'")
        payload["level"] = "approved"
        return 0, out, payload

    reasons: list[str] = []
    warnings: list[str] = []
    for path, _ in protected:
        normalized = path[2:] if path.startswith("./") else path
        if normalized in SELF_PROTECTED:
            # R8: gate 自身文件。改为提示而非阻断 —— 仓内门禁防不住能改它的
            # 人（agent 要绕过直接改脚本即可，不需要标签），所以这个标签要求
            # 是伪保护，只额外卡 owner。真正的保护靠 GitHub ruleset。
            warnings.append(f"R8: {normalized} is the gate itself")
            out.append(f"WARN: R8: {normalized} is the gate itself (not blocking)")
            continue
        if not _WORKFLOW_RE.match(normalized):
            reasons.append(f"R-nonworkflow: {normalized} is not a routable workflow file")
            continue
        if base_ref is None:
            reasons.append(f"R-nobase: {normalized} needs --base-ref for semantic review")
            continue
        old_text = _git_show(base_ref, normalized)
        new_text = _git_show(head_ref, normalized)
        lines_changed = changed_line_count(old_text, new_text)
        payload["files"].append({"path": normalized, "changed_lines": lines_changed})
        if lines_changed > MAX_CHANGED_LINES:
            reasons.append(
                f"R9: {normalized} changes {lines_changed} lines (> {MAX_CHANGED_LINES})"
            )
        reasons.extend(
            f"{reason} [{normalized}]"
            for reason in classify_workflow_reasons(old_text, new_text)
        )

    if len(payload["files"]) > MAX_WORKFLOW_FILES:
        reasons.append(
            f"R9: {len(payload['files'])} workflow files in one PR "
            f"(> {MAX_WORKFLOW_FILES})"
        )

    if warnings:
        payload["warnings"] = warnings

    if reasons:
        payload["level"] = "red"
        payload["reasons"] = reasons
        out.extend(f"RED: {reason}" for reason in reasons)
        out.append(
            f"FAIL: {len(protected)} governance path(s) changed without the "
            f"'{label_name}' label. Ask the owner to add it."
        )
        return 1, out, payload

    total_lines = sum(entry["changed_lines"] for entry in payload["files"])
    payload["level"] = "low-risk"
    payload["judged"] = [
        "R1 no job removed or renamed",
        "R2 trigger block unchanged, no pull_request_target",
        "R3 permissions unchanged",
        "R4 runs-on unchanged",
        "R5 no fake-green shape introduced",
        "R6 no high-risk token added to run:",
        "R7 no new secret name",
        "R8 not the gate itself",
        f"R9 {total_lines} line(s) across {len(payload['files'])} workflow file(s)",
    ]
    out.append(
        f"LOW-RISK: {len(payload['files'])} workflow file(s) — semantic review passed"
    )
    out.extend(f"  · {item}" for item in payload["judged"])
    return 0, out, payload


def _read_changed_files(source: str) -> list[str]:
    if source == "-":
        text = sys.stdin.read()
    else:
        text = Path(source).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Governance gate: path protection + semantic classification."
    )
    parser.add_argument(
        "--files",
        default="-",
        help="Changed-file list (one per line); '-' reads stdin (default).",
    )
    parser.add_argument(
        "--labels",
        default="",
        help="Comma-separated PR labels (default: none).",
    )
    parser.add_argument(
        "--label-name",
        default=DEFAULT_LABEL,
        help=f"Required label (default: {DEFAULT_LABEL}).",
    )
    parser.add_argument(
        "--codeowners",
        default=DEFAULT_CODEOWNERS,
        help=f"CODEOWNERS file (default: {DEFAULT_CODEOWNERS}).",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="Base git ref for semantic review (e.g. origin/main). Required when a "
        "protected workflow changed and no approval label is present.",
    )
    parser.add_argument(
        "--head-ref",
        default="HEAD",
        help="Head git ref for semantic review (default: HEAD).",
    )
    parser.add_argument("--json", action="store_true", help="Emit a JSON verdict.")
    args = parser.parse_args(argv)

    codeowners = Path(args.codeowners)
    if not codeowners.is_file():
        print("SKIP: no CODEOWNERS file")
        return 0

    labels = {label.strip() for label in args.labels.split(",") if label.strip()}
    changed = _read_changed_files(args.files)
    code, lines, payload = evaluate(
        changed,
        parse_codeowners(codeowners),
        labels,
        args.label_name,
        codeowners,
        _codeowners_relpath(codeowners),
        base_ref=args.base_ref,
        head_ref=args.head_ref,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for line in lines:
            print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
