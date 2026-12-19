# Omni Suite — Compatibility Matrix

| Suite | OL    | OPP   | ORF   | Notes              |
|-------|-------|-------|-------|--------------------|
| 0.2.0 | 0.4.4 | 0.6.1 | 0.4.3 | Agent onboarding + E2E test health + CI infra |
| 0.2.1 | 0.4.5 | 0.6.2 | 0.4.4 | E2E-07, E2E-14, E2E-15, E2E-64, E2E-65 surgical cherry-picks |
| 0.2.2 | 0.4.5 | 0.6.3 | 0.4.4 | OPP v0.6.3 (stderr handler for verbose mode UX) |
| 0.2.3 | 0.4.6 | 0.6.4 | 0.4.5 | E2E-74/77/78/79/80/81/82/83 — full E2E-74/75/76 + shield/md2pptx/CSV/docling fixes |
| 0.2.4 | 0.5.6 | 0.6.6 | 0.4.5 | 13-issue batch: doc cleanup, OPP#8/9/10, OL#8/9/10/18, ORF#5/12/13 |
| 0.2.5 | 0.5.7 | 0.7.5 | 0.4.10 | Doc cleanup batch: OPP#17, OL#20, ORF#15, e2e#22 |
| 0.2.6 | 0.5.8 | 0.7.7 | 0.4.12 | Pipeline version sync |
| 0.2.7 | 0.5.9 | 0.7.9 | 0.4.15 | PDF→HTML→XLIFF→HTML→PDF pipeline: ORF#17 fix, OPP pdf2html, ORF html2pdf+xliff2pdf |
| 0.2.8 | 0.5.9 | 0.8.0 | 0.4.16 | PDF pipeline polish: OPP#20 (PDF2HTML integration), OPP#21 (skeleton <head>+page-break), OPP#22 (base64 filter), ORF#20 (options.css), ORF#21 (inline skeleton_html + CLI pdf format) |
| 0.2.9 | 0.5.9 | 0.8.1 | 0.4.16 | OPP#24 — PDF image position fix: strip inaccurate <img> coords from PyMuPDF HTML, rebuild with `page.get_image_info()` bbox + `doc.extract_image()` (preserves original encoding) |
| 0.3.0 | 0.5.9 | 0.8.2 | 0.4.16 | OPP#26 — zero body margin/padding + <p> margin in DEFAULT_PDF2HTML_CSS (eliminates +12pt Y image offset) |
| 0.4.0 | 0.5.9 | 0.9.0 | 0.4.16 | OPP#28 — CRITICAL: correct PDF text + image positions for top-left page space. Fixes OPP#24's wrong bottom-left origin assumption (M.d<0 → use bbox[1], not page_h-bbox[3]). Adds `position:absolute` to <p> tags. 552pt image offset resolved. |
| 0.4.0 | 0.7.1 | 0.9.1 | 0.4.17 | OL v0.7.1 (21 MCP tools, quality gates), OPP v0.9.1 patch, ORF v0.4.17 Foreman/Specialist |
| 0.5.0 | 0.7.2 | 0.10.0 | 0.5.0 | OPP#80 — per-paragraph table cells: `table_{t}_r{r}_c{c}_para{p}` resname (opt-in via `OPP_TABLE_PARAGRAPH_UNITS`, default off). Contract 1.0 -> 1.1. Bare resname semantics unchanged. OL 0.7.2 is the pinned release. |
| 0.5.1 | 0.7.3 | 0.10.0 | 0.5.1 | OL 0.7.3: `mcp>=2` 提进基础依赖（OL#281）+ fake LLM cue 修复（OL#299，e2e#507）；ORF 0.5.1: `orf doctor` + `--json` 错误信封 + KNOWN_ISSUES（ORF#155/#157/#152）。 |

## Consumption model (since suite 0.5.0 + this decoupling)

The suite is a **pure consumer** of the three member repos: they are installed as
**pinned published releases** from PyPI, never as source trees.

```toml
# pyproject.toml -> [project].dependencies
"omni-pre-processor==0.10.0",
"omni-localizer==0.7.3",
"omni-re-formatter==0.5.1",
```

- `[tool.uv.workspace] members` keeps only the in-repo `omni_security` package.
- There is no `path = "Omni_*"` source and no editable install of a member repo.
- Bumping a member means: publish that member, then change the pin here **and**
  add a row to the table above. The two must move together.

## How to check installed versions

```bash
.venv_ol/bin/python -c "import importlib.metadata; print('opp:', importlib.metadata.version('omni-pre-processor')); print('ol:', importlib.metadata.version('omni-localizer')); print('orf:', importlib.metadata.version('omni-re-formatter'))"
cat VERSION
```

## Versioning policy

- Suite version follows semver (MAJOR.MINOR.PATCH)
- Submodule versions move independently
- A Suite release pins the 3 submodule versions tested together
- `setup_dev.sh` asserts submodule versions match this matrix
