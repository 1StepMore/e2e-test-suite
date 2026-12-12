#!/usr/bin/env bash
# ci_install_suite.sh — the one place that installs this repo's Python deps.
#
# Why a script instead of inline `run:` blocks (e2e#502):
#   1. The same install ran in several workflows; one copy means one place to
#      change.
#   2. `.github/workflows/` is a governance-gated surface (R2/R3/R5/R9 all watch
#      it). A dependency change must not require an owner-approved workflow
#      diff, so the substance lives here and workflows only call it.
#
# This is the pinned-release form (#502): the three member packages are consumed
# as published releases (`omni-pre-processor`, `omni-localizer[...]`,
# `omni-re-formatter` pinned in pyproject.toml), not as source trees cloned into
# this workspace. `omni_security` is in-tree, so it stays editable.
#
# The `-c` constraint is load-bearing: an unconstrained install re-resolves each
# member's dependency tree and silently upgrades typer/click/litellm away from
# uv.lock (measured typer 0.24.2->0.27.2, click 8.4.1->8.5.0, litellm
# 1.89.2->1.102.0). Those libraries render the frozen CLI --help fixtures, so
# the drift turns Gate 4 red (e2e#58).
#
# Usage: ci_install_suite.sh [--pip] [extra pip arguments...]
#   default  : uv + .venv (the e2e job's layout)
#   --pip    : system pip (the contract/lint jobs, which do not create a venv)
#   extras   : forwarded verbatim, e.g. `markdownify readability-lxml`
#
# Both modes read the same constraint file, so every job resolves typer/click/
# litellm from uv.lock and the frozen --help fixtures stay comparable.
set -euo pipefail

MODE=uv
EXTRAS=()
for arg in "$@"; do
  case "$arg" in
    --pip) MODE=pip ;;
    *)     EXTRAS+=("$arg") ;;
  esac
done

PY="${PY:-.venv/bin/python}"

# The contract/lint/hardening jobs never install uv, but every job must resolve
# from the same lock — otherwise typer/click drift and the frozen --help
# fixtures stop being comparable to what the e2e job produces (e2e#502, #509).
if ! command -v uv >/dev/null 2>&1; then
  python3 -m pip install --quiet uv
fi

uv export --locked --all-packages --no-hashes --format requirements-txt \
  | grep -v '^-e ' > /tmp/lock-constraints.txt

# After #509 the three members are pinned releases pulled in by `.[dev]`;
# omni_security stays in-tree, so only it is installed editable.
if [ "$MODE" = "pip" ]; then
  pip install -e ./omni_security -e ".[dev]" ${EXTRAS[@]+"${EXTRAS[@]}"} \
    -c /tmp/lock-constraints.txt
else
  uv pip install --python "$PY" -e ./omni_security -e ".[dev]" \
    ${EXTRAS[@]+"${EXTRAS[@]}"} \
    -c /tmp/lock-constraints.txt
fi
