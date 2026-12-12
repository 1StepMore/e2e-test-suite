#!/usr/bin/env bash
# =============================================================================
# clone_subrepos.sh — RETIRED (suite#502 consumer mode)
# =============================================================================
# The suite no longer clones member-repo source trees. OPP/OL/ORF are consumed
# as PyPI releases pinned in pyproject.toml (suite#502). CI installs with:
#   pip install -e ./omni_security -e ".[dev]"
#
# This script is kept as a clear no-op so any stale caller gets an explicit
# message instead of a confusing clone/failure.
# =============================================================================
set -euo pipefail

echo "[retired] scripts/clone_subrepos.sh: member-repo source-tree mode was retired in suite#502." >&2
echo "          OPP/OL/ORF are PyPI releases pinned in pyproject.toml; no clone needed." >&2
echo "          Install with: pip install -e ./omni_security -e \".[dev]\"" >&2
exit 0
