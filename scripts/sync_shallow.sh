#!/usr/bin/env bash
# ============================================================================
# sync_shallow.sh — RETIRED (suite#502 consumer mode)
# ============================================================================
# The suite no longer carries member-repo source trees (Omni_Pre_Processor/,
# Omni_Localizer/, Omni_Re_Formatter/). OPP/OL/ORF are consumed as PyPI
# releases pinned in pyproject.toml (suite#502). There is nothing to sync.
#
# To change a member version, bump the pin in pyproject.toml and regenerate
# the lock.
# ============================================================================
set -euo pipefail

echo "[retired] scripts/sync_shallow.sh: member-repo source-tree mode was retired in suite#502." >&2
echo "          OPP/OL/ORF are PyPI releases pinned in pyproject.toml; there is nothing to sync." >&2
echo "          To update a member, bump its pin in pyproject.toml and refresh the lock." >&2
exit 0
