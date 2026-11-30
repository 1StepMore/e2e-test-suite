"""loader.py — phase 1 of the validation engine: scenario discovery + schema
validation (see `scenarios/STANDARDS.md` for the schema contract).

The loader is the contract (guide §2.4): a scenario that reaches the
executor was already validated; one that fails validation is rejected at
load time, before any real call runs.  Rejection is loud by design — a
malformed scenario raises :class:`ScenarioError` naming the file and the
rule violated, never silently skipped, never counted as coverage.

Discovery is a recursive glob over ``scenarios/**/*.yaml`` (dot-dirs
skipped): new files are picked up with zero registration.  The glob is the
registration mechanism (guide §3.1 phase 1).

Only Python 3.13 stdlib + PyYAML — no other dependencies (guide §3.6).
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Closed field sets (guide §2.4: "an unrecognized key is a typo in waiting,
# and the loader should reject it rather than guess").
# ---------------------------------------------------------------------------

#: Allowed top-level scenario fields: the guide §2.1 header + §2.4 defaults,
#: plus the D12 additions (``instructions``, per-step ``standard`` citations)
#: and the regression pair (guide §2.1).
_SCENARIO_FIELDS = frozenset(
    {
        "name",              # required — unique identifier
        "description",       # required — what the scenario proves
        "steps",             # required — non-empty list of steps
        "category",          # optional — grouping label (default "general")
        "requires_env",      # optional — list of env var names (AND gate)
        "requires_env_any",  # optional — OR group: any ONE env var suffices
        "requires_llm",      # optional — capability gate: OL config must
                             # resolve >= 1 usable model for every role
        "min_passing",       # optional — partial-pass: int count
        "pass_ratio",        # optional — partial-pass: float fraction
        "regression",        # optional — marks a regression scenario
        "regression_issue",  # optional — bug reference pinned (required with regression)
        "instructions",      # optional (D12) — human-readable "what to do"
        "cleanup_steps",     # optional — steps run best-effort after the main steps
        "tier",              # optional (plan todo 9) — tier model:
                             # 1 = no keys hermetic, 2 = LLM key,
                             # 3 = paid/external/network (default 1)
        "level",             # optional (C-01) — user level the scenario
                             # serves: "agent-user" | "human-quality"
                             # (no default; T-19 makes it mandatory)
        "family_override",   # optional (issue #205) — declared family for a
                             # scenario whose derived family differs from its
                             # level; requires family_override_reason
        "family_override_reason",  # required with family_override (issue #205)
        "known_gap",         # optional (T-17) — scenario asserts a bar the
                             # pipeline cannot yet meet; excluded from the
                             # pass bar.  Must live under a ``known-gaps/``
                             # directory (enforced by the contract lint).
    }
)

#: The C-01-approved user-level set.  Wave 0 resolved "every level of
#: user" to the two validation mission families; a scenario declaring a
#: ``level`` outside this set is rejected at load time (never silently
#: coerced).  ``level`` has no default while T-19 is outstanding, so
#: scenarios that predate it still load; T-19 flips it to required.
LEVELS = frozenset({"agent-user", "human-quality"})

# ---------------------------------------------------------------------------
# OS temp-root substitution (e2e-test-suite#322)
# ---------------------------------------------------------------------------

#: Placeholder replaced at load time with the run's OS temp root (the same
#: root the runner's sandbox default is built from — ``tempfile.gettempdir()``,
#: see ``cli.py``).  Scenario steps must not hardcode POSIX ``/tmp``: on
#: native Windows a literal ``/tmp`` resolves to the *current drive root*
#: (``D:\tmp``), which lies outside that allowlist, so PathValidator denies
#: every such step before its own assertions can run (49/50 residual
#: failures in the #319/#321 Windows first runs).  On POSIX
#: ``tempfile.gettempdir()`` *is* ``/tmp`` (absent ``$TMPDIR``), so the
#: substitution is byte-identical to the previous behaviour there.
#:
#: Two spellings, because the contexts need different separators:
#:
#: - ``$OMNI_TMPDIR``  → forward-slash form (``C:/Users/.../Temp``).  Safe
#:   inside Python snippet sources (a raw backslash before ``U`` would form
#:   a ``\U`` unicode escape and break compilation) and inside shlex-split
#:   CLI commands; Windows accepts forward-slash paths natively.  Also used
#:   for ``collect_artifacts`` paths and mcp ``arguments`` — both are
#:   consumed through ``Path()``, which normalizes either separator.
#: - ``$OMNI_TMPDIR_NATIVE`` → ``str(tempfile.gettempdir())`` unmodified
#:   (backslashes on Windows).  For ``expect`` assertions: module CLIs echo
#:   paths through ``Path`` normalisation, so the printed form is native,
#:   and a full-path ``stdout_has`` token must match that form.  When the
#:   token is followed by forward-slash path segments
#:   (``$OMNI_TMPDIR_NATIVE/omni_val/x``), the *whole path* — root and
#:   segments — is re-joined with ``os.sep``: on Windows the CLI prints
#:   ``Temp\omni_val\x`` (``Path`` normalises every separator), so only a
#:   fully native token can substring-match it.  On POSIX ``os.sep`` is
#:   ``/`` and the rendering is byte-identical to the pre-#322 text.
TMPDIR_PLACEHOLDER = "$OMNI_TMPDIR"
TMPDIR_PLACEHOLDER_NATIVE = "$OMNI_TMPDIR_NATIVE"

#: ``$OMNI_TMPDIR_NATIVE`` followed by at least one forward-slash path
#: segment — rendered through ``os.sep`` end-to-end (see above).
_TMPDIR_NATIVE_PATH_RE = re.compile(r"\$OMNI_TMPDIR_NATIVE(?:/[\w.%@+-]+)+")


def _substitute_tmpdir(value: Any) -> Any:
    """Recursively replace the temp-root placeholders in every string.

    Dicts, lists and strings are walked; non-container values pass through.
    Strings without either placeholder are returned as-is (a new object is
    still allocated for containers, which is fine — the loaded scenario is
    not aliased anywhere).
    """
    forward = Path(tempfile.gettempdir()).as_posix()
    native = str(tempfile.gettempdir())

    def _native_path(match: re.Match[str]) -> str:
        rest = match.group(0)[len(TMPDIR_PLACEHOLDER_NATIVE):]
        return native + rest.replace("/", os.sep)

    if isinstance(value, str):
        if "$OMNI_TMPDIR_NATIVE" in value:
            # Whole-path render first: the bare-token replace below would
            # otherwise leave the trailing ``/segment`` in forward form.
            value = _TMPDIR_NATIVE_PATH_RE.sub(_native_path, value)
            value = value.replace(TMPDIR_PLACEHOLDER_NATIVE, native)
        if TMPDIR_PLACEHOLDER in value:
            # Only after the NATIVE token: ``$OMNI_TMPDIR`` is a prefix of it.
            value = value.replace(TMPDIR_PLACEHOLDER, forward)
        return value
    if isinstance(value, list):
        return [_substitute_tmpdir(item) for item in value]
    if isinstance(value, dict):
        return {key: _substitute_tmpdir(item) for key, item in value.items()}
    return value

#: Allowed per-step fields (guide §2.2 + §2.4 + D12).  ``expect`` is the
#: mandatory heart of every step; ``standard`` is an opaque citation string
#: (D12), resolved against STANDARDS.md anchors by the contract lint (todo 9).
_STEP_FIELDS = frozenset(
    {
        "name",               # optional — human-readable label
        "kind",               # required — surface selector: mcp | cli | python
        "tool",               # mcp kind — the named tool
        "arguments",          # mcp kind — parameters (default {})
        "command",            # cli/python kind — the exact command line
        "expect",             # required — the assertions the response must satisfy
        "timeout_seconds",    # optional — hard wall-clock cap for this step
        "recovery_steps",     # optional — steps run only after the primary fails
        "collect_artifacts",  # optional — files/payloads the step proves exist
        "standard",           # optional (D12) — STANDARDS.md#<anchor> citation
        "instructions",       # optional (D12) — per-step "what to check" text
        "known_gap",          # optional (T-17) — step asserts the published
                              # bar but the pipeline cannot meet it yet; its
                              # failure is excluded from the scenario verdict.
        "recheck_by",         # required with step-level known_gap (issue
                              # #206) — ISO date by which the waiver must be
                              # re-verified; the lint rejects a missing or
                              # past date.
    }
)

#: The closed set of surface kinds this suite's engine can dispatch
#: (plan todo 6: cli → subprocess, mcp → in-process real module tool
#: function, python → subprocess python snippet).  HTTP is deferred.
KINDS = ("mcp", "cli", "python")


class ScenarioError(ValueError):
    """A scenario file failed validation at load time.

    Carries the offending file path and the human-readable rule that was
    violated, so the message reads e.g. ``scenarios/opp/bad.yaml: step 2
    missing 'expect'``.
    """

    def __init__(self, path: str | Path, rule: str) -> None:
        self.path = str(path)
        self.rule = rule
        super().__init__(f"{self.path}: {rule}")


# ---------------------------------------------------------------------------
# Step-level validation
# ---------------------------------------------------------------------------


def _validate_collect_artifacts(
    artifacts: Any, path: str | Path, where: str
) -> None:
    if artifacts is None:
        return
    if not isinstance(artifacts, list):
        raise ScenarioError(path, f"{where} 'collect_artifacts' must be a list")
    for i, entry in enumerate(artifacts, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ScenarioError(
                path,
                f"{where} 'collect_artifacts' entry {i} must be a mapping "
                f"with a 'path' string",
            )


def _validate_step(step: Any, path: str | Path, where: str) -> None:
    """Validate one step dict (guide §2.2/§2.4).  *where* names the step in
    the error message, e.g. ``step 2`` or ``cleanup step 1``."""
    if not isinstance(step, dict):
        raise ScenarioError(path, f"{where} must be a mapping, got {type(step).__name__}")

    unknown = set(step) - _STEP_FIELDS
    if unknown:
        raise ScenarioError(
            path,
            f"{where} has unknown field(s): {', '.join(sorted(unknown))} "
            f"(allowed: {', '.join(sorted(_STEP_FIELDS))})",
        )

    # kind: the surface selector — required per step (guide §2.4).
    kind = step.get("kind")
    if kind is None:
        raise ScenarioError(
            path, f"{where} missing 'kind' (must be one of mcp|cli|python)"
        )
    if kind not in KINDS:
        raise ScenarioError(
            path,
            f"{where} has invalid 'kind' {kind!r} (must be one of mcp|cli|python)",
        )

    # expect: the mandatory heart of every step (guide §2.2).  A missing or
    # empty block cannot be graded — the step is not falsifiable, so it is
    # invalid at load time (mirrors the contract lint).
    expect = step.get("expect")
    if not isinstance(expect, dict) or not expect:
        raise ScenarioError(path, f"{where} missing 'expect' (every step must be falsifiable)")

    # Call spec by kind: mcp names a tool, cli/python a command (guide §2.2).
    if kind == "mcp":
        if not isinstance(step.get("tool"), str) or not step["tool"]:
            raise ScenarioError(path, f"{where} of kind 'mcp' missing 'tool'")
        step.setdefault("arguments", {})
    else:
        if not isinstance(step.get("command"), str) or not step["command"]:
            raise ScenarioError(path, f"{where} of kind {kind!r} missing 'command'")

    timeout = step.get("timeout_seconds")
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ScenarioError(
            path, f"{where} 'timeout_seconds' must be a positive number, got {timeout!r}"
        )

    standard = step.get("standard")
    if standard is not None and not isinstance(standard, str):
        raise ScenarioError(
            path,
            f"{where} 'standard' must be a string citation (e.g. "
            f"STANDARDS.md#exit-codes), got {standard!r}",
        )

    instructions = step.get("instructions")
    if instructions is not None and not isinstance(instructions, str):
        raise ScenarioError(
            path, f"{where} 'instructions' must be a string, got {instructions!r}"
        )

    known_gap = step.get("known_gap")
    if known_gap is not None and not isinstance(known_gap, bool):
        raise ScenarioError(
            path, f"{where} 'known_gap' must be a boolean, got {known_gap!r}"
        )
    step.setdefault("known_gap", False)

    _validate_collect_artifacts(step.get("collect_artifacts"), path, where)

    # Secondary steps are steps too: recovery steps run only after the
    # primary fails; their own expect decides whether the recovery worked
    # (guide §2.2).  Same closed schema, empty lists allowed.
    if "recovery_steps" in step:
        _validate_steps(
            step["recovery_steps"], path, f"{where} recovery step", require_non_empty=False
        )
        step.setdefault("recovery_steps", [])
    else:
        step["recovery_steps"] = []


def _validate_steps(
    steps: Any,
    path: str | Path,
    where: str,
    require_non_empty: bool = True,
) -> None:
    """Validate a list of steps.  *where* is the singular label, e.g.
    ``step`` (top-level) or ``cleanup step``."""
    if not isinstance(steps, list):
        raise ScenarioError(path, f"{where}s must be a list, got {type(steps).__name__}")
    if require_non_empty and not steps:
        raise ScenarioError(
            path,
            f"{where}s must be a non-empty list (a scenario with no steps is a "
            f"declaration, not a proof — guide §2.1)",
        )
    for i, step in enumerate(steps, 1):
        _validate_step(step, path, f"{where} {i}")


# ---------------------------------------------------------------------------
# Scenario-level validation + defaults
# ---------------------------------------------------------------------------


def validate_scenario(scenario: dict[str, Any], path: str | Path) -> dict[str, Any]:
    """Validate one scenario dict against the guide §2 schema.

    Returns the scenario with defaults applied — the same dict the executor
    consumes (category ``general``, ``requires_env`` ``[]``,
    ``requires_env_any`` ``[]``, ``requires_llm`` ``False``, ``tier`` 1,
    ``cleanup_steps`` ``[]``, per-step ``arguments``/``recovery_steps``
    ``{}``/``[]``).

    Raises
    ------
    ScenarioError
        Naming *path* and the violated rule.  Unknown top-level fields are
        rejected (guide §2.4); ``requires_env`` / ``requires_env_any`` must
        be lists of strings; ``regression: true`` requires
        ``regression_issue`` (guide §2.1); ``min_passing`` / ``pass_ratio``
        are validated at load time (guide §2.7).
    """
    path = Path(path)
    if not isinstance(scenario, dict):
        raise ScenarioError(
            path, f"scenario must be a YAML mapping, got {type(scenario).__name__}"
        )

    unknown = set(scenario) - _SCENARIO_FIELDS
    if unknown:
        raise ScenarioError(
            path,
            f"unknown top-level field(s): {', '.join(sorted(unknown))} "
            f"(allowed: {', '.join(sorted(_SCENARIO_FIELDS))})",
        )

    for field in ("name", "description"):
        if not isinstance(scenario.get(field), str) or not scenario[field].strip():
            raise ScenarioError(path, f"missing required field '{field}'")

    if "steps" not in scenario:
        raise ScenarioError(path, "missing required field 'steps'")
    _validate_steps(scenario["steps"], path, "step")

    # Optional header fields — type-checked, then defaults applied.
    requires_env = scenario.get("requires_env")
    if requires_env is not None:
        if not isinstance(requires_env, list) or any(
            not isinstance(v, str) for v in requires_env
        ):
            raise ScenarioError(
                path,
                f"'requires_env' must be a list of strings, got {requires_env!r}",
            )
    scenario.setdefault("requires_env", [])

    # requires_env_any is the OR counterpart (PR-A): a scenario is
    # configured if at least ONE of its vars resolves, even when some
    # requires_env vars are missing.  An empty list is valid — it means
    # "no OR group declared", i.e. today's AND-only behaviour.
    requires_env_any = scenario.get("requires_env_any")
    if requires_env_any is not None:
        if not isinstance(requires_env_any, list) or any(
            not isinstance(v, str) for v in requires_env_any
        ):
            raise ScenarioError(
                path,
                f"'requires_env_any' must be a list of strings, got {requires_env_any!r}",
            )
    scenario.setdefault("requires_env_any", [])

    # requires_llm (e2e-test-suite#473) is a capability declaration, not a
    # vendor-key list: ``true`` means the engine must ask the shared
    # ``omni_suite.llm_channel`` gate whether OL's config resolves a usable
    # model for every role. Absent/false is byte-identical to the old gate.
    requires_llm = scenario.get("requires_llm")
    if requires_llm is not None and not isinstance(requires_llm, bool):
        raise ScenarioError(
            path,
            f"'requires_llm' must be a boolean, got {requires_llm!r}",
        )
    scenario.setdefault("requires_llm", False)

    category = scenario.get("category")
    if category is not None and not isinstance(category, str):
        raise ScenarioError(path, f"'category' must be a string, got {category!r}")
    scenario.setdefault("category", "general")

    instructions = scenario.get("instructions")
    if instructions is not None and not isinstance(instructions, str):
        raise ScenarioError(path, f"'instructions' must be a string, got {instructions!r}")

    # tier model (plan todo 9): 1 = no keys hermetic, 2 = LLM
    # key, 3 = paid/external/network.  Optional with default 1 — the CLI
    # ``--tier`` filter runs only scenarios whose tier matches.
    tier = scenario.get("tier")
    if tier is not None and (
        isinstance(tier, bool)
        or not isinstance(tier, int)
        or tier not in (1, 2, 3)
    ):
        raise ScenarioError(
            path,
            f"'tier' must be an integer in 1|2|3 (1=no keys hermetic, "
            f"2=LLM key, 3=paid/external/network), got {tier!r}",
        )
    scenario.setdefault("tier", 1)

    level = scenario.get("level")
    if level is not None and level not in LEVELS:
        raise ScenarioError(
            path,
            f"'level' must be one of {sorted(LEVELS)} (agent-user = "
            f"conformance, human-quality = result quality), got {level!r}",
        )

    # Partial-pass policy (guide §2.7): validated at load time.
    min_passing = scenario.get("min_passing")
    if min_passing is not None and (
        isinstance(min_passing, bool)
        or not isinstance(min_passing, int)
        or min_passing <= 0
    ):
        raise ScenarioError(
            path, f"'min_passing' must be a positive integer, got {min_passing!r}"
        )
    pass_ratio = scenario.get("pass_ratio")
    if pass_ratio is not None and (
        isinstance(pass_ratio, bool)
        or not isinstance(pass_ratio, float)
        or not (0 < pass_ratio <= 1)
    ):
        raise ScenarioError(
            path, f"'pass_ratio' must be a float in (0, 1], got {pass_ratio!r}"
        )

    # Regression pair (guide §2.1): ``regression: true`` pins a bug reference.
    regression = scenario.get("regression")
    if regression is not None and not isinstance(regression, bool):
        raise ScenarioError(path, f"'regression' must be a boolean, got {regression!r}")
    if regression and not isinstance(scenario.get("regression_issue"), str):
        raise ScenarioError(
            path,
            "'regression: true' requires 'regression_issue' naming the pinned "
            "bug reference (e.g. \"#104\")",
        )
    regression_issue = scenario.get("regression_issue")
    if regression_issue is not None and not isinstance(regression_issue, str):
        raise ScenarioError(
            path, f"'regression_issue' must be a string, got {regression_issue!r}"
        )

    known_gap = scenario.get("known_gap")
    if known_gap is not None and not isinstance(known_gap, bool):
        raise ScenarioError(
            path, f"'known_gap' must be a boolean, got {known_gap!r}"
        )
    scenario.setdefault("known_gap", False)

    cleanup_steps = scenario.get("cleanup_steps")
    if cleanup_steps is not None:
        _validate_steps(
            cleanup_steps, path, "cleanup step", require_non_empty=False
        )
    scenario.setdefault("cleanup_steps", [])

    return scenario


# ---------------------------------------------------------------------------
# Phase 1: load — recursive glob over the scenarios directory
# ---------------------------------------------------------------------------


def load_scenarios(scenarios_dir: str | Path = "scenarios") -> list[dict[str, Any]]:
    """Discover and validate every ``*.yaml`` scenario under *scenarios_dir*.

    Recursive glob (guide §3.1 phase 1): a YAML file dropped anywhere in the
    tree is picked up with zero registration.  Dot-directories are skipped,
    files are processed in sorted order for deterministic runs, and an empty
    or missing directory yields ``[]`` (the ``scenarios/`` library has no
    YAML until Wave 3).

    Returns
    -------
    list[dict]
        Validated scenario dicts with defaults applied (see
        :func:`validate_scenario`).

    Raises
    ------
    ScenarioError
        For the first malformed file, naming the file path and the rule
        violated — never silently skipped, never counted as coverage.
    """
    sd = Path(scenarios_dir)
    scenarios: list[dict[str, Any]] = []
    if not sd.is_dir():
        return scenarios

    # Canonical rule lives in scripts/validation/scenario_discovery.py
    # (issue #223 P2.1) — kept inline here because the MCP server may start
    # from an arbitrary cwd where scripts.* imports cannot resolve.
    for yaml_path in sorted(sd.rglob("*.yaml")):
        # Only dot components below the scenarios root are hidden (#266).
        rel = yaml_path.relative_to(sd)
        if any(part.startswith(".") for part in rel.parts):
            continue
        try:
            with open(yaml_path, encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ScenarioError(yaml_path, f"failed to parse YAML: {exc}") from exc
        if data is None:
            raise ScenarioError(yaml_path, "empty YAML file — expected a scenario mapping")
        scenarios.append(_substitute_tmpdir(validate_scenario(data, yaml_path)))

    return scenarios
