#!/usr/bin/env bash
# ci_install_suite.sh — the one place that installs this repo's Python deps.
#
# Why a script instead of two inline `run:` blocks (e2e#502):
#   1. The same install ran twice inside e2e-tests.yml, and several other
#      workflows need it too. One copy means one place to change.
#   2. `.github/workflows/` is a governance-gated surface: five of the nine
#      RED rules in scripts/check_governance_paths.py are about editing it.
#      A dependency change must not require an owner-approved workflow diff, so
#      the substance lives here (a normal path) and workflows only call it.
#
# The `-c` constraint is load-bearing: an unconstrained editable install
# re-resolves each member's dependency tree and silently upgrades
# typer/click/litellm away from uv.lock (measured typer 0.24.2->0.27.2,
# click 8.4.1->8.5.0, litellm 1.89.2->1.102.0). Those libraries render the
# frozen CLI --help fixtures, so the drift turns Gate 4 red (e2e#58).
#
# Behaviour is identical to the inline block this replaced: same members, same
# extras, same constraint file. Changing WHAT gets installed is a separate,
# reviewable edit to this file — that is the point of extracting it.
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

MEMBERS=(-e ./omni_security -e ./Omni_Pre_Processor -e "./Omni_Localizer[mcp]" -e ./Omni_Re_Formatter)

if [ "$MODE" = "pip" ]; then
  pip install "${MEMBERS[@]}" ${EXTRAS[@]+"${EXTRAS[@]}"} -c /tmp/lock-constraints.txt
else
  uv pip install --python "$PY" "${MEMBERS[@]}" ${EXTRAS[@]+"${EXTRAS[@]}"} \
    -c /tmp/lock-constraints.txt
fi
