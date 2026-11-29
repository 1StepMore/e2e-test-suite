# Scripts — Omni Suite Dev Utilities

A collection of developer utilities for the Omni Suite pipeline.

| Script | Purpose | When to use |
|--------|---------|-------------|
| `bumpversion.py` | Bump version across OPP, OL, ORF simultaneously (patch or minor). | Before a release to keep all submodule versions in sync. |
| `check_readiness.py` | Production-readiness checker. Auto-verifies all 🔧 items from PRODUCTION_READINESS.md and reports pass/fail per version (V1..V11). | Before a production deployment or release cut. |
| `corpus_generator.py` | Generate a real-world document corpus with tables, images, complex formatting. Lives in `test_corpus/` at the suite root (idempotent). | When you need realistic test documents for matrix or regression testing. |
| `equivalence_checker.py` | Compare outputs from two matrix runs (e.g. CLI vs MCP) to verify equivalent results. | After changing a transport layer (CLI/MCP) to confirm output parity. |
| `fidelity_checker.py` | Content fidelity checker for the format matrix. Compares source/output text, tables, and image counts, computing preservation scores. | During matrix verification to quantify output quality. |
| `format_matrix_verifier.py` | Engine of the Omni Suite self-driven loop. Iterates the realistic input × output × transport matrix, exercises each cell end-to-end, and reports a markdown matrix table. | Full pipeline format-matrix regression testing. |
| `install_md2pptx.sh` | Clone `MartinPacker/md2pptx` to a stable path, make it executable, symlink to `~/.local/bin`. Idempotent. | One-time setup for MD → PPTX conversion support. |
| `mcp_matrix_verifier.py` | Runs the same 195 cells as the CLI matrix but via MCP tool calls instead of subprocess CLI invocations. | Testing MCP server integration and comparing against CLI baseline. |
| `omo_loop.py` | L3 OMO loop wrapper for Omni Suite. Runs OPP→OL→ORF pipeline, checks 5-6 cheap gates, accumulates consecutive green cycles, and diagnoses red cycles. | Automated iterative improvement / self-driven loop. |
| `phase1_runner.py` | Phase 1 comprehensive format matrix test runner. Tests OPP→OL→ORF across all input formats, output formats, language pairs, and pipeline paths. | Batch pipeline verification across the full format matrix. |
| `report_comparison.py` | Content + structure acceptance report for one OPP→OL→ORF run. Reads DOCX via `word/document.xml` (`w:t`), enforces `source_lang_residue` / `skipped_units` / `tag_residue` / `llm_refusal` gates plus exact paragraph/image/position parity (exit 0 = PASS, 1 = FAIL/INCOMPLETE, 2 = input error). Writes `<run_dir>/Comparison-Report-Detailed.md`. | `python scripts/report_comparison.py <run_id> [--runs-base DIR] [--suite DIR] [--path A]... [--json]` |
| `setup_dev.sh` | Omni Suite dev environment setup. Detects OS + Python version, auto-clones the 3 sub-repos (OPP/OL/ORF) if missing, creates/activates shared venv, installs all modules in editable mode, copies `.env.example`, verifies pandoc. | First-time setup on a new machine or after a fresh clone. |
| `setup_dev.ps1` | Native-Windows twin of `setup_dev.sh` (no WSL needed). Builds `.venv_win/`, auto-clones missing sub-repos (Step 1.5, same `OMNI_*_URL` overrides, #462), pip editable install of root + 3 sub-repos, version check vs `COMPATIBILITY.md`, `.env`, pandoc, C-3 smoke. | First-time setup on Windows without WSL. |
| `sync_shallow.sh` | **DEPRECATED** — stub that errors with a clear message. Previously synced git submodules; OPP/OL/ORF are now regular top-level directories. | Should not be used; kept for reference. |
| `sync_version_docs.py` | Sync version tables in top-level docs (README, AGENTS, COMPATIBILITY) from `pyproject.toml`. Single source of truth. | After version bumps, to keep documentation in sync. |
| `test_setup_dev_layout.sh` | Tests for `setup_dev.sh` WORKSPACE_ROOT layout detection (e2e#18). Verifies child layout and standalone layout detection. | After modifying `setup_dev.sh` to verify layout detection still works. |
| `test_setup_dev_clone.ps1` | Tests for `setup_dev.ps1` auto-clone (`Initialize-SubRepos`, #462): fresh clone from `OMNI_*_URL` fixtures, idempotent re-run, re-clone after deleting one sub-repo, and both failure paths (bad URL, non-clone dir). Windows-only; skips on other hosts. | After modifying the clone logic in `setup_dev.ps1`. |
| `validate_docx_rids.py` | Validate that all `<w:drawing>` rId references exist in `<Relationships>` for a given DOCX file. | Debugging broken image references in DOCX output. |
| `verify_mcp.py` | MCP smoke test orchestrator. Runs the comprehensive MCP smoke test suite and reports per-module results. | After MCP server changes to confirm all tools respond correctly. |
| `verify_usability.py` | Thin pytest orchestrator for usability verification. Runs focused test suites per module, reports a pass/fail matrix. Exits 0 only if ALL groups pass. | Quick sanity check that all modules are basically functional. |

## Auto-clone Behavior

Both entry points automatically clone the 3 sub-repos (`Omni_Pre_Processor/`, `Omni_Localizer/`, `Omni_Re_Formatter/`) if they are missing — e.g., after a fresh `git clone` of the suite: `setup_dev.sh` at Step 1.5 (right after OS detection, before the Python check) and `setup_dev.ps1` at Step 1.5 (after the Python check, before venv creation; #462). A directory that exists without `.git` is reported as an actionable error instead of being clobbered.

Clone URLs can be overridden via environment variables:

| Env Var | Default |
|---------|---------|
| `OMNI_OPP_URL` | `https://github.com/1StepMore/Omni_Pre_Processor.git` |
| `OMNI_OL_URL` | `https://github.com/1StepMore/Omni_Localizer.git` |
| `OMNI_ORF_URL` | `https://github.com/1StepMore/Omni_Re_Formatter.git` |

These defaults track the real ones in `setup_dev.sh` (and `clone_subrepos.sh`), which point at
the `1StepMore` primaries. The `renanzai40/*_BackUp` mirrors are **frozen disaster-recovery
snapshots** (last written when `origin` was unreachable) — never point these at them, or a fresh
setup silently develops against stale sub-repo code. `clone_subrepos.sh` also accepts
`OMNI_*_REF` to pin a branch/tag/SHA; CI leaves it at `main`.

Set any of these to point to a fork, a local path (for offline testing), or a mirror:

```bash
export OMNI_OPP_URL=/path/to/local/Omni_Pre_Processor
export OMNI_OL_URL=https://github.com/my-fork/Omni_Localizer.git
bash scripts/setup_dev.sh --check-only
```

> **Note**: The `turnkey/` subdirectory contains additional deployment/automation scripts.
