"""Format Matrix Verifier — engine of the Omni Suite self-driven loop.

Iterates the realistic input × output × transport matrix and exercises
each cell end-to-end. Reports a markdown matrix table; exits 0 if all
non-skipped cells pass.

Cells that require missing CLI binaries (md2pptx, pandoc, aspose)
auto-skip with a clear reason.

This is the "T" gate in the convergence loop: if any cell fails,
the orchestrator (or MVA bug-fix) takes over.

Usage:
    python scripts/format_matrix_verifier.py                  # CLI
    python scripts/format_matrix_verifier.py --json          # JSON output
    python scripts/format_matrix_verifier.py --suite-root .  # custom root
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Direct execution bootstrap — ONE documented insertion (issue #223 P2.1):
# the sibling import below goes through the scripts package, which needs
# the suite root on sys.path when this file is run as a script.
_SCRIPTS_DIR = Path(__file__).resolve().parent
_SUITE_ROOT = _SCRIPTS_DIR.parent
if str(_SUITE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SUITE_ROOT))

# ---------------------------------------------------------------------------
# Availability gates
# ---------------------------------------------------------------------------

def _which(name: str) -> bool:
    return shutil.which(name) is not None


def _can_import(name: str) -> bool:
    try:
        __import__(name)
        return True
    except ImportError:
        return False


#: Modules every cell needs. Probed before the matrix runs so a broken
#: environment reports one clear error instead of ~195 red cells (e2e#105).
REQUIRED_MODULES = ("opp.cli", "ol_cli", "orf")


def _safe_exists(path: Path) -> bool:
    """``exists()`` that survives unstat-able paths.

    Windows stat'ing into a WSL checkout (e.g. ``.venv_ol``) raises
    ``OSError [WinError 1920]`` instead of returning False — the probe must
    treat that as "not usable here", not crash the whole matrix.
    """
    try:
        return path.exists()
    except OSError:
        return False


def _select_interpreter(suite_root: Path) -> Path:
    """The interpreter the cells will run under.

    Factored out so ``preflight`` probes exactly what the cells will use.
    A preflight that checked a *different* interpreter would pass while
    every cell failed.

    Platform-aware (same family as validation dispatch #321, which covered
    only ``omni_mcp/validation/dispatch.py``): POSIX prefers ``.venv_ol``,
    Windows prefers ``.venv_win``; the other platform's venv stays a fallback
    for WSL checkouts inspected from either side.
    """
    candidates = [
        suite_root / ".venv_ol" / "bin" / "python",
        suite_root / ".venv_win" / "Scripts" / "python.exe",
    ]
    if os.name == "nt":
        candidates.reverse()
    for candidate in candidates:
        if _safe_exists(candidate):
            return candidate
    return Path(sys.executable)


def _venv_site_packages(suite_root: Path) -> Path:
    """The platform-matching venv site-packages directory."""
    if os.name == "nt":
        return suite_root / ".venv_win" / "Lib" / "site-packages"
    return suite_root / ".venv_ol" / "lib" / "python3.13" / "site-packages"


def _cell_env(
    suite_root: Path,
    real_llm: bool = False,
    real_pandoc: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, str]:
    """The environment every cell subprocess runs under.

    The three modules are resolved through ``PYTHONPATH``, not through an
    installed distribution, so the preflight has to import them with this
    same env or it will probe a path the cells never use.

    The fake seams are ON by default so the matrix runs without network access
    or an external pandoc binary. They are **not transparent**, though:

    * ``OMNI_TEST_FAKE_LLM`` echoes the source prefixed with ``[zh] ``, which
      breaks markdown table syntax (the header row stops starting with ``|``).
    * ``OMNI_TEST_FAKE_PANDOC`` returns a fixed template, so the artifact is
      unrelated to the input.

    A cell run under either seam proves pipeline wiring only — never content
    quality. Pass ``real_llm`` / ``real_pandoc`` to turn them off and measure
    what the product actually produces (needs an LLM key / a real pandoc).

    ``cache_dir`` isolates the per-run ORF cache so fake-seam artifacts never
    pollute the production cache (#429).
    """
    env = os.environ.copy()
    if not real_llm:
        env["OMNI_TEST_FAKE_LLM"] = "1"
    else:
        env.pop("OMNI_TEST_FAKE_LLM", None)
    if not real_pandoc:
        env["OMNI_TEST_FAKE_PANDOC"] = "1"
    else:
        env.pop("OMNI_TEST_FAKE_PANDOC", None)
    # suite#502: member repos are installed as PyPI packages (no src trees).
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [
        env.get("PYTHONPATH", ""),
        str(_venv_site_packages(suite_root)),
    ]))
    # OPP's wheel ships no config/default.yaml (OPP#200): every OPP CLI/MCP
    # entry point raises FileNotFoundError without OPP_CONFIG_PATH. The suite
    # fixture is the harness-side bypass; an operator value wins.
    if not env.get("OPP_CONFIG_PATH"):
        opp_fixture = suite_root / "tests" / "contract" / "fixtures" / "opp_config.yaml"
        if opp_fixture.is_file():
            env["OPP_CONFIG_PATH"] = str(opp_fixture)
    if cache_dir is not None:
        env["OMNI_CACHE_DIR"] = str(cache_dir)
    return env


def preflight(python: Path, env: dict[str, str]) -> list[str]:
    """Return the pipeline modules this interpreter cannot import.

    Empty = usable. Only ``REQUIRED_MODULES`` is a hard prerequisite: without
    OPP/OL/ORF every cell fails, so a broken environment must stop the matrix
    with one clear error (exit 2 in ``main``) instead of ~195 red cells
    (e2e#105).

    Optional format dependencies (``weasyprint`` / ``aspose.email`` /
    ``extract_msg`` / ``nbformat``) are deliberately *not* checked here: they
    only skip the cells that need them (e2e#499). Treating them as a hard
    failure made any default venv without the email extras unable to run even
    ``--subset docx``. ``main`` reports an all-skipped run separately.

    Mirrors ``scripts/nightly_gap.py:preflight`` so both matrix entry
    points agree on what "the environment is broken" means.
    """
    missing: list[str] = []
    for mod in REQUIRED_MODULES:
        try:
            r = subprocess.run(
                [str(python), "-c", f"import {mod}"],
                capture_output=True, text=True, timeout=120, env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            missing.append(f"{mod} ({type(exc).__name__})")
            continue
        if r.returncode != 0:
            missing.append(mod)
    return missing


#: Importable module behind each pip-kind key in AVAILABILITY. The keys are
#: matrix labels (``aspose_email``); the values are what
#: ``python -c "import <mod>"`` must import (``aspose.email``) under the cells'
#: env. The two are not mechanically related (``extract_msg`` is one module,
#: not ``extract.msg``), so the mapping is explicit.
AVAILABILITY_MODULES: dict[str, str] = {
    "weasyprint": "weasyprint",
    "aspose_email": "aspose.email",
    "extract_msg": "extract_msg",
    "nbformat": "nbformat",
}

AVAILABILITY = {
    # Pandoc-backed outputs are always runnable *for the matrix*, because
    # _cell_env() unconditionally exports OMNI_TEST_FAKE_PANDOC=1 and ORF ships
    # _install_fake_pandoc() for exactly that mode. Gating this on a PATH binary
    # made 73 md-path cells skip on native Windows (pypandoc's bundled
    # pandoc.exe is never on PATH) even though the fake seam can exercise them -
    # verified: docx subset went 7P/14S -> 13P/8S/0F with this change.
    "pandoc": True,
    "md2pptx": _which("md2pptx"),
    "weasyprint": _can_import("weasyprint"),
    # pandoc's PDF writer shells out to a LaTeX engine, so these are the
    # probes that actually answer "can this machine render a PDF?" (e2e#504).
    "pdflatex": _which("pdflatex"),
    "xelatex": _which("xelatex"),
    "aspose_email": _can_import("aspose.email"),
    "extract_msg": _can_import("extract_msg"),
    "nbformat": _can_import("nbformat"),
}

# Per-key accounting for the probe above. kind is "binary" (an external
# executable, never a pip dependency — installed by scripts/install_md2pptx.sh
# or check_deps.sh) or "pip" (an importable package); the second element names
# the manifest that declares it. tests/test_probe_declaration_consistency.py
# holds every AVAILABILITY key to one of the two kinds and every "pip" key to a
# real manifest entry, so the same probe cannot resolve differently on two
# machines (e2e#130).
KNOWN_ENV_DEPENDENCIES: dict[str, tuple[str, str]] = {
    "pandoc": ("binary", "scripts/install_md2pptx.sh / check_deps.sh"),
    "md2pptx": ("binary", "scripts/install_md2pptx.sh"),
    # suite#502: member repos are PyPI packages, so their declarations live in the
    # installed release metadata, not in a source tree. "dist:<name>" tells the
    # probe-consistency test to read importlib.metadata.requires("<name>").
    "weasyprint": ("pip", "dist:omni-re-formatter"),
    # #504: pandoc needs a real PDF engine behind it (LaTeX); its presence alone
    # does not mean a pdf cell can run.
    "pdflatex": ("binary", "texlive-latex-base (apt) / MiKTeX (Windows)"),
    "xelatex": ("binary", "texlive-xetex (apt) / MiKTeX (Windows)"),
    "aspose_email": ("pip", "dist:omni-re-formatter"),
    "extract_msg": ("pip", "dist:omni-pre-processor"),
    "nbformat": ("pip", "pyproject.toml"),
}


#: Engines that can actually render a PDF, in ORF's preference order.
#: ``pandoc`` is deliberately absent: it only orchestrates, and its PDF
#: writer needs one of these underneath (e2e#504).
PDF_ENGINE_KEYS = ("weasyprint", "pdflatex", "xelatex")


def _pdf_engine_available() -> bool:
    """True when at least one real PDF engine is usable on this machine.

    WeasyPrint is ORF's pure-Python default; the LaTeX engines are what
    pandoc's PDF path invokes. Gating on ``pandoc`` alone turned a missing
    TeX distribution into a row of false-red PDF cells (``'pdflatex' not
    found``) instead of honest skips.
    """
    return any(AVAILABILITY.get(key, False) for key in PDF_ENGINE_KEYS)


def _pip_probe_modules() -> tuple[str, ...]:
    """Importable modules behind the pip-kind keys, in ledger order."""
    return tuple(
        AVAILABILITY_MODULES[key]
        for key, (kind, _manifest) in KNOWN_ENV_DEPENDENCIES.items()
        if kind == "pip"
    )


def _probe_import(python: Path, module: str, env: dict[str, str]) -> bool:
    """True when *python* can import *module* under *env*.

    Same subprocess route as :func:`preflight` on purpose: the answer must be
    about the interpreter that runs the cells, not about the one that happened
    to launch this script (e2e#499).
    """
    try:
        result = subprocess.run(
            [str(python), "-c", f"import {module}"],
            capture_output=True, text=True, timeout=120, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def refresh_availability(python: Path, env: dict[str, str]) -> dict[str, bool]:
    """Probe every availability key against the interpreter the cells use.

    Pip-kind keys run ``python -c "import <mod>"`` exactly like
    :func:`preflight`; binary keys stay on PATH via :func:`_which`; ``pandoc``
    stays unconditionally available because ``_cell_env()`` enables ORF's
    fake-pandoc seam. Mutates and returns the module-level ``AVAILABILITY`` so
    ``_check_skip`` keeps its signature (e2e#499).
    """
    for key, (kind, _manifest) in KNOWN_ENV_DEPENDENCIES.items():
        if key == "pandoc":
            AVAILABILITY[key] = True
        elif kind == "binary":
            AVAILABILITY[key] = _which(key)
        else:
            AVAILABILITY[key] = _probe_import(python, AVAILABILITY_MODULES[key], env)
    return AVAILABILITY


# Map format names to their availability key in AVAILABILITY.
# Used by both input and output availability checks in _check_skip().
_AVAIL_MAP: dict[str, str] = {
    "docx": "pandoc",
    "odt": "pandoc",
    "epub": "pandoc",
    "rtf": "pandoc",
    "icml": "pandoc",
    # PDF is NOT pandoc-backed: ORF renders MD→PDF with WeasyPrint (pure
    # Python). README: "Pure Python path: MD→HTML and MD→PDF (weasyprint
    # engine) do not depend on pandoc." Mapping it to pandoc made the report
    # label real PDF conversions as fake-seam cells.
    "pdf": "weasyprint",
    "pptx": "md2pptx",
    "msg": "aspose_email",
}


# ---------------------------------------------------------------------------
# Matrix definition
# ---------------------------------------------------------------------------

ALL_INPUTS: list[str] = [
    "docx", "pptx", "xlsx",
    "html", "epub", "pdf",
    "csv", "json", "xml",
    "eml", "ipynb",
]

ALL_OUTPUTS: list[str] = [
    "docx", "odt", "epub", "html", "rtf", "pdf",
    "pptx", "icml", "srt",
    "csv", "xlsx", "xml",
    "ipynb", "eml", "json",
]

XLIFF_INPUTS: list[str] = [
    "docx", "pptx", "xlsx", "html", "epub", "eml",
]

XLIFF_OUTPUTS: list[str] = [
    # xlsx added by e2e-test-suite#92 (OPP#94 + ORF#66): xliff2xlsx now
    # backfills a spreadsheet skeleton, so `xlsx -> xlsx` is a real cell.
    # Without it here the cell is never generated and silently disappears
    # from the matrix rather than being reported.
    "docx", "pptx", "epub", "html", "odt", "xlsx",
]


def _build_full_matrix() -> list[tuple[str, str, str]]:
    return [(i, o, "md") for i in ALL_INPUTS for o in ALL_OUTPUTS]


def _build_full_xliff_matrix() -> list[tuple[str, str, str]]:
    return [(i, o, "xliff") for i in XLIFF_INPUTS for o in XLIFF_OUTPUTS]


MD_PATH_MATRIX: list[tuple[str, str]] = [(i, o) for i, o, _ in _build_full_matrix()]
XLIFF_PATH_MATRIX: list[tuple[str, str]] = [(i, o) for i, o, _ in _build_full_xliff_matrix()]

FULL_MATRIX: list[tuple[str, str, str]] = (
    _build_full_matrix() + _build_full_xliff_matrix()
)


# Skip rules. Two formats:
#   ("axis", fmt, reason) where axis ∈ {"input", "output"} — skip if that
#     axis's format is `fmt` and the corresponding tool is unavailable.
#   ("input_fmt", "output_fmt", reason) — skip a specific input→output pair.
#
# History (suite corpus-enrichment round, 2026-11-20): the four corpus-blind
# static rules ("*", "json") / ("*", "srt") / ("pptx", "xlsx") /
# ("xlsx", "pptx") were REPLACED by the runtime guards in ``_runtime_md_skip``
# which inspect the actual extracted MD (same frozen reason strings, so
# nightly_gap.EXEMPT_SKIP_REASONS accounting is unchanged). Probes showed the
# old blanket rules were also *wrong* for several inputs: OPP's JSONExtractor
# already emits ``json_field:`` kv lines + a fenced block, and the enriched
# minimal fixtures carry GFM tables / SRT cues / JSON fences through OPP for
# docx, pptx, xlsx, xml, eml, ipynb.
SKIP_RULES: list[tuple[str, str, str]] = [
    # md2pptx gates the MD path only: MD2PPTXConverter shells out to the
    # md2pptx CLI, while the XLIFF path's xliff2pptx is a same-container
    # re-injector (no md2pptx dependency — xliff2pptx.py has no subprocess).
    ("output", "pptx", "md2pptx CLI not installed"),
    ("output", "docx", "pandoc not installed"),
    # PDF needs a real rendering engine, not just pandoc (e2e#504). Keep the
    # reason copy-pasteable: it is what a reader sees in matrix.md.
    ("output", "pdf",
     "no PDF engine (weasyprint/pdflatex/xelatex); install: "
     "pip install 'omni-re-formatter[weasyprint]' or "
     "apt-get install texlive-latex-base"),
    ("output", "odt", "pandoc not installed"),
    ("output", "epub", "pandoc not installed"),
    ("output", "rtf", "pandoc not installed"),
    ("output", "icml", "pandoc not installed"),
    ("input", "msg", "extract-msg not installed"),
    ("output", "msg", "aspose-email-foss not installed"),
    ("input", "ipynb", "nbformat not installed"),
    # XLIFF path: OPP produces skeleton.zip only for SOME input formats.
    # EPUB DOES (OPP#39 a8d9499 — epub.py builds one with data-trans-unit-id
    # injected; ORF declares EPUB backfill at apply_xliff.py:108), and the
    # epub → epub cell passes end-to-end, so its cells are runnable.
    # HTML DOES too (OPP#92, 1ac5357 — pipeline.save_skeleton packages
    # skeleton_html as a top-level index.html entry, which ORF's
    # detect_from_skeleton and xliff2html both accept), so its cells are
    # runnable as well.
    # XLSX DOES too (OPP#94, 6c2a5d8 — the skeleton is the original workbook
    # bytes verbatim plus an `xliff_map.json` sidecar; ORF's xliff2xlsx consumes
    # it). The map is a sidecar rather than injected data-trans-unit-id
    # attributes because SpreadsheetML is strict OOXML and would reject them.
    # XLIFF cross-format: ORF converters assume same-format skeleton+output.
    # Only same-format XLIFF cells are supported.
    ("xliff_xfmt", "*", "XLIFF cross-format not supported by ORF converters"),
]


# ---------------------------------------------------------------------------
# Cell execution
# ---------------------------------------------------------------------------

@dataclass
class CellResult:
    inp: str
    outp: str
    path: str  # "md" or "xliff"
    status: str  # "pass", "skip", "fail"
    duration_s: float
    detail: str = ""
    skip_reason: str = ""
    fidelity: float = 0.0
    fidelity_detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class MatrixResult:
    cells: list[CellResult] = field(default_factory=list)
    total_duration_s: float = 0.0

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cells if c.status == "pass")

    @property
    def skipped(self) -> int:
        return sum(1 for c in self.cells if c.status == "skip")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.cells if c.status == "fail")

    def to_dict(self) -> dict:
        return {
            "total": len(self.cells),
            "passed": self.passed,
            "skipped": self.skipped,
            "failed": self.failed,
            "duration_s": self.total_duration_s,
            "cells": [c.to_dict() for c in self.cells],
        }


#: Skip reasons that mean "this interpreter lacks an optional format
#: dependency", mapped to the module label shown in the summary. Content
#: guards (no table / cues / JSON payload) are deliberately absent: a cell
#: skipped for its fixture is not evidence about the environment.
MISSING_DEP_SKIP_REASONS: dict[str, str] = {
    "md2pptx CLI not installed": "md2pptx",
    "pandoc not installed": "pandoc",
    "pandoc/weasyprint not installed": "weasyprint",
    "extract-msg not installed": "extract_msg",
    "aspose-email-foss not installed": "aspose.email",
    "nbformat not installed": "nbformat",
}


def _missing_dep_skips(result: MatrixResult) -> tuple[int, list[str]]:
    """(cells skipped for a missing dependency, sorted module labels)."""
    modules: set[str] = set()
    count = 0
    for cell in result.cells:
        module = MISSING_DEP_SKIP_REASONS.get(cell.skip_reason)
        if module is not None:
            count += 1
            modules.add(module)
    return count, sorted(modules)


def _missing_deps_exit_code(
    result: MatrixResult, allow_missing_deps: bool = False,
) -> int:
    """Exit code after a matrix run, with missing deps handled honestly.

    A missing optional dependency only skips its own cells, so any passing
    cell keeps the existing verdict. But when *nothing* passed and the skips
    are all missing-dependency skips, exit 0 would be a fake green: the
    interpreter could not run the requested cells at all. That is exit 2
    unless ``--allow-missing-deps`` explicitly accepts the all-skip run.
    """
    if result.failed:
        return 1
    if result.passed:
        return 0
    missing_cells, _modules = _missing_dep_skips(result)
    if missing_cells and not allow_missing_deps:
        return 2
    return 0


def _check_skip(inp: str, outp: str, path: str) -> str | None:
    """Return skip reason if the cell should be skipped, else None."""
    for rule in SKIP_RULES:
        axis, fmt, reason = rule
        if axis == "input" and fmt == inp:
            # msg → extract_msg, ipynb → nbformat; other input formats
            # route through _AVAIL_MAP (most are always-available).
            avail_key = ("extract_msg" if fmt == "msg" else
                         "nbformat" if fmt == "ipynb" else
                         _AVAIL_MAP.get(fmt))
            if avail_key is not None and not AVAILABILITY.get(avail_key, False):
                return reason
        elif axis == "output" and fmt == outp:
            if fmt == "pdf":
                # PDF: pandoc availability proves nothing here — without a
                # PDF engine (weasyprint or a LaTeX engine) every PDF cell
                # would fail with ``'pdflatex' not found`` (e2e#504).
                if not _pdf_engine_available():
                    return reason
            elif fmt == "pptx" and path != "md":
                # md2pptx gates the MD path only (see SKIP_RULES comment):
                # the XLIFF path backfills via xliff2pptx, a re-injector
                # with no md2pptx dependency.
                continue
            else:
                avail_key = _AVAIL_MAP.get(fmt)
                if avail_key and not AVAILABILITY.get(avail_key, False):
                    return reason
        elif axis == "*" and fmt == outp:
            return reason
        elif axis == inp and fmt == outp:
            return reason
        elif axis == "xliff" and fmt == inp and path == "xliff":
            return reason
        elif axis == "xliff_xfmt" and path == "xliff" and inp != outp:
            return reason
    return None


#: Formats whose artifacts are text, so a whitespace-only file is as empty as
#: a 0-byte one. Other binary formats (docx, xlsx, ...) are only checked for
#: size 0 — a non-empty binary blob is a legitimate artifact. pdf/pptx get a
#: content-level probe below: a blank container is non-empty bytes but no
#: content (e2e#521).
TEXT_ARTIFACT_FORMATS: frozenset[str] = frozenset({
    "csv", "json", "srt", "xml", "html", "md", "txt", "ipynb", "eml",
})


def _pdf_artifact_defect(path: Path) -> str | None:
    """Content-level non-emptiness for a PDF artifact (e2e#521).

    A 764-byte blank PDF is non-empty at the byte level but carries zero
    extractable characters, so the size-only check scored it PASS. pymupdf is
    a declared dev dependency; when it is missing we fail loudly instead of
    silently skipping the probe (a silent skip would restore the false green).
    """
    try:
        import pymupdf
    except ImportError:
        return "cannot verify pdf content: pymupdf is not available"
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:  # noqa: BLE001 - any parse failure is a defect
        return f"produced unreadable pdf: {type(exc).__name__}: {exc}"
    try:
        text = "".join(page.get_text() for page in doc)
    except Exception as exc:  # noqa: BLE001 - corrupt page/content stream
        return f"produced unreadable pdf: {type(exc).__name__}: {exc}"
    finally:
        doc.close()
    if text.strip() == "":
        return "pdf has 0 extractable characters"
    return None


def _pptx_artifact_defect(path: Path) -> str | None:
    """Content-level non-emptiness for a PPTX artifact (e2e#521).

    Same class of false green as the blank PDF: a slide deck whose shapes carry
    no text is a container, not content. Uses python-pptx (already a dev
    dependency); when it is unavailable the size-only check stays as-is rather
    than adding a new dependency.
    """
    try:
        from pptx import Presentation
    except ImportError:
        return None
    try:
        prs = Presentation(str(path))
        texts: list[str] = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    texts.append(shape.text_frame.text)
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        for cell in row.cells:
                            texts.append(cell.text)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a defect
        return f"produced unreadable pptx: {type(exc).__name__}: {exc}"
    if "".join(texts).strip() == "":
        return "pptx has 0 extractable characters"
    return None


def _artifact_defect(path: Path, outp: str) -> str | None:
    """Return a defect reason when the produced artifact is unusable, else None.

    A PASS cell must have produced *content*. Before e2e#228 the matrix only
    asserted ``orf_out.exists()``, so ten ``MD→CSV`` cells whose intermediate
    Markdown carried no table were scored PASS on a 0-byte ``result.csv``.
    Size 0 is a defect for every format; for text formats whitespace-only
    content is the same nothing under a different byte count, and pdf/pptx get
    a content-level probe because a blank container is non-empty bytes with no
    content (e2e#521).

    Deliberately no size floors beyond that: a legitimate tiny output (an
    empty HTML fragment body, a one-row CSV) must still PASS.
    """
    if not path.exists():
        return f"produced no output at {path}"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return f"produced unreadable output: {type(exc).__name__}: {exc}"
    if size == 0:
        return "produced empty output (0 bytes)"
    if outp in TEXT_ARTIFACT_FORMATS:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"produced unreadable output: {type(exc).__name__}: {exc}"
        if text.strip() == "":
            return "produced empty output (whitespace only)"
    if outp == "pdf":
        return _pdf_artifact_defect(path)
    if outp == "pptx":
        return _pptx_artifact_defect(path)
    return None


#: Shared with the MCP verifier so both transports emit the identical skip
#: reason for the MD→CSV no-table runtime guard (e2e-test-suite#234). The
#: static SKIP_RULES cannot see the extracted MD, so this guard runs per cell
#: after OPP produces the intermediate Markdown — in both channels.
MD_CSV_TABLE_SKIP_REASON = "MD→CSV requires a table; intermediate MD has none"

#: Runtime-guard reason strings, frozen on purpose: nightly_gap.py's
#: EXEMPT_SKIP_REASONS matches them by substring, so any rewording silently
#: reclassifies exempt skips as needs-cleanup debt (and vice versa).
MD_SRT_SKIP_REASON = "MD→SRT requires timestamped cues; no timestamps in fixture"
MD_JSON_SKIP_REASON = "MD→JSON requires JSON code block or OPP key=value source"
MD_PPTX_XLSX_SKIP_REASON = "PPTX→XLSX: no table content in slide fixture"

#: Frozen mirrors of ORF's channel regexes (orf.channels.md2srt /
#: orf.channels.md2json). Local copies because the verifier process itself
#: does not carry the module-src PYTHONPATH the cells get from ``_cell_env``;
#: tests/test_format_matrix_verifier.py::TestRuntimeGuards asserts both
#: mirrors stay equal to the channel patterns so they cannot drift.
SRT_BLOCK_PATTERN_MIRROR = re.compile(
    r"(\d+)\n(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})\n(.*?)(?=\n\n|\Z)",
    re.DOTALL,
)
JSON_BLOCK_PATTERN_MIRROR = re.compile(r"```json\s*(.*?)\s*(?:```|$)", re.DOTALL)
OPP_KV_PATTERN_MIRROR = re.compile(
    r"^json_field:([A-Za-z_\u4e00-\u9fff0-9][\w.\u3002\[\]0-9]*)\s*=\s*(.*)$"
)


def _has_srt_cues(md_text: str) -> bool:
    """True when the Markdown carries real SRT cue blocks.

    md2srt *passthroughs* the whole MD when no cues match, which would score
    a prose document as a bogus subtitle artifact — so the guard pre-empts.
    """
    return SRT_BLOCK_PATTERN_MIRROR.search(md_text) is not None


def _has_json_payload(md_text: str) -> bool:
    """True when the Markdown carries what ORF's md2json accepts: a fenced
    ```json block whose content PARSES (a mangled fence — e.g. OL's FAKE
    translation prefixing prose lines and full-widthing punctuation — would
    make md2json raise, so the guard treats unparseable fences as absent)
    or OPP ``json_field:`` kv lines. Patterns are frozen local mirrors of
    the channel's own regexes, drift-guarded by tests.
    """
    m = JSON_BLOCK_PATTERN_MIRROR.search(md_text)
    if m:
        try:
            json.loads(m.group(1))
            return True
        except json.JSONDecodeError:
            pass  # mangled fence — fall through to the kv check
    return any(OPP_KV_PATTERN_MIRROR.match(line) for line in md_text.splitlines())


def _runtime_md_skip(outp: str, md_text: str, inp: str = "") -> str | None:
    """Corpus-content runtime guards for the MD path, run after OPP.

    Replaces the four corpus-blind static rules ("*", "json") / ("*", "srt")
    / ("pptx", "xlsx") / ("xlsx", "pptx"): the extracted MD is the truth
    about whether a cell can produce real content. A cell whose intermediate
    MD lacks the structure its target format needs still skips — with the
    SAME frozen reason string as before — but a fixture that *does* carry
    the structure now runs the cell end-to-end instead of being blanket-
    skipped. The pptx→xlsx pair keeps its own guard because md2xlsx with a
    table-less MD emits an empty-but-valid workbook (a bogus PASS that the
    old static rule existed to prevent).
    """
    if outp == "csv" and not _has_markdown_table(md_text):
        return MD_CSV_TABLE_SKIP_REASON
    if outp == "srt" and not _has_srt_cues(md_text):
        return MD_SRT_SKIP_REASON
    if outp == "json" and not _has_json_payload(md_text):
        return MD_JSON_SKIP_REASON
    if inp == "pptx" and outp == "xlsx" and not _has_markdown_table(md_text):
        return MD_PPTX_XLSX_SKIP_REASON
    return None

_SEPARATOR_CELL_RE = re.compile(r":?-{3,}:?")


def _is_markdown_table_separator(line: str) -> bool:
    """True for a ``|---|:---:|---|`` separator row (GFM table syntax)."""
    stripped = line.strip()
    if not stripped or "|" not in stripped:
        return False
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    return bool(cells) and all(_SEPARATOR_CELL_RE.fullmatch(c) for c in cells)


def _has_markdown_table(md_text: str) -> bool:
    """True when the Markdown carries a real table (GFM pipe table or HTML).

    Used by the MD→CSV branch: ORF's md2csv needs a table to emit anything.
    A header row immediately followed by a separator row is required so
    prose that merely contains a ``|`` is not mistaken for a table.
    """
    if re.search(r"<table[\s>]", md_text, re.IGNORECASE):
        return True
    lines = md_text.splitlines()
    for i in range(len(lines) - 1):
        if "|" in lines[i] and _is_markdown_table_separator(lines[i + 1]):
            return True
    return False


def _resolve_fixture(inp: str, dest: Path, corpus_mode: str, suite_root: Path) -> bool:
    """Write or copy the input fixture. Returns True on success."""
    if corpus_mode == "real":
        corpus = suite_root / "test_corpus" / f"complex.{inp}"
        if corpus.exists():
            import shutil
            shutil.copy2(corpus, dest)
            return dest.exists()
    _write_minimal_fixture(inp, dest)
    return dest.exists()


def _run_one_cell(
    suite_root: Path, inp: str, outp: str, path: str, tmp_root: Path,
    corpus_mode: str = "minimal", fidelity_enabled: bool = False,
    real_llm: bool = False, real_pandoc: bool = False, cell_timeout: int = 120,
) -> CellResult:
    """Run a single input→output cell end-to-end via the chosen path.

    MD path:
    1. OPP extracts input → MD
    2. OL translates MD (FAKE_LLM) → translated MD
    3. ORF backfills translated MD → output

    XLIFF path:
    1. OPP extracts input → XLIFF + skeleton.zip
    2. OL translates XLIFF → translated XLIFF
    3. ORF backfills translated XLIFF + skeleton → output
    """
    t0 = time.monotonic()
    skip = _check_skip(inp, outp, path)
    if skip:
        return CellResult(inp, outp, path, "skip", 0.0, skip_reason=skip)

    cell_dir = tmp_root / f"{path}_{inp}_to_{outp}"
    cell_dir.mkdir(parents=True, exist_ok=True)
    src = cell_dir / f"sample.{inp}"
    if not _resolve_fixture(inp, src, corpus_mode, suite_root):
        return CellResult(inp, outp, path, "skip", 0.0, skip_reason=f"no fixture for {inp}")

    env = _cell_env(suite_root, real_llm=real_llm, real_pandoc=real_pandoc,
                    cache_dir=tmp_root / "_cache")
    py = _select_interpreter(suite_root)

    if path == "md":
        result = _run_md_path(py, env, suite_root, src, cell_dir, inp, outp, t0,
                              cell_timeout=cell_timeout)
    elif path == "xliff":
        result = _run_xliff_path(py, env, suite_root, src, cell_dir, inp, outp, t0,
                                 cell_timeout=cell_timeout)
    else:
        return CellResult(inp, outp, path, "fail", time.monotonic() - t0,
                          detail=f"unknown path: {path}")

    if fidelity_enabled and result.status == "pass":
        orf_out = cell_dir / f"result.{outp}"
        if orf_out.exists():
            try:
                from scripts.fidelity_checker import compute_fidelity
                fr = compute_fidelity(src, orf_out, outp)
                result.fidelity = fr.overall
                result.fidelity_detail = fr.to_dict()
            except Exception as e:
                result.detail = f"{result.detail}  [fidelity error: {e}]".strip()

    return result


def _run_md_path(py, env, suite_root, src, cell_dir, inp, outp, t0,
                 cell_timeout: int = 120) -> CellResult:
    """MD intermediate path: input → MD → translated MD → output."""
    try:
        r1 = subprocess.run(
            [str(py), "-m", "opp.cli", str(src), "--target-format", "md",
             "--source-lang", "en", "--target-lang", "zh",
             "--output-dir", str(cell_dir)],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r1.returncode != 0:
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OPP: {r1.stderr[:200]}")
        md_out = cell_dir / f"{src.stem}.md"
        if not md_out.exists():
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OPP: no .md at {md_out}")

        if not md_out.exists():
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OPP: no .md at {md_out}")

        try:
            md_text = md_out.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OPP: unreadable md: {exc}")
        runtime_skip = _runtime_md_skip(outp, md_text, inp)
        if runtime_skip:
            return CellResult(inp, outp, "md", "skip", time.monotonic() - t0,
                              skip_reason=runtime_skip)

        ol_dir = cell_dir / "ol"
        ol_dir.mkdir(exist_ok=True)
        r2 = subprocess.run(
            [str(py), "-m", "ol_cli", "translate-md", str(md_out),
             "-s", "en", "-t", "zh", "-o", str(ol_dir),
             "-c", str(suite_root / "tests" / "contract" / "fixtures" / "ol_config_hermetic.yaml")],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r2.returncode != 0:
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OL: {r2.stderr[:200]}")
        ol_md = ol_dir / f"{md_out.name}"
        if not ol_md.exists():
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"OL: no translated output at {ol_md}")

        orf_out = cell_dir / f"result.{outp}"
        r3 = subprocess.run(
            [str(py), "-m", "orf.cli", "apply-md", str(ol_md),
             "--target-format", outp, "--output", str(orf_out)],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r3.returncode != 0:
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"ORF: {r3.stderr[:200]}")
        if not orf_out.exists():
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"ORF: no output at {orf_out}")
        defect = _artifact_defect(orf_out, outp)
        if defect:
            return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                              detail=f"ORF: {defect}")

    except subprocess.TimeoutExpired:
        return CellResult(inp, outp, "md", "fail", time.monotonic() - t0, detail="timeout")
    except Exception as e:
        return CellResult(inp, outp, "md", "fail", time.monotonic() - t0,
                          detail=f"{type(e).__name__}: {e}")

    return CellResult(inp, outp, "md", "pass", time.monotonic() - t0)


def _run_xliff_path(py, env, suite_root, src, cell_dir, inp, outp, t0,
                    cell_timeout: int = 120) -> CellResult:
    """XLIFF intermediate path: input → XLIFF+skeleton → translated XLIFF → output."""
    try:
        r1 = subprocess.run(
            [str(py), "-m", "opp.cli", str(src), "--target-format", "both",
             "--source-lang", "en", "--target-lang", "zh",
             "--output-dir", str(cell_dir)],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r1.returncode != 0:
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"OPP: {r1.stderr[:200]}")
        xlf_path = cell_dir / f"{src.stem}.xlf"
        skeleton_path = cell_dir / f"{src.stem}.skeleton.zip"
        if not xlf_path.exists():
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"OPP: no .xlf at {xlf_path}")
        if not skeleton_path.exists():
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"OPP: no skeleton at {skeleton_path}")

        ol_dir = cell_dir / "ol"
        ol_dir.mkdir(exist_ok=True)
        r2 = subprocess.run(
            [str(py), "-m", "ol_cli", "translate-xliff", str(xlf_path),
             "-s", "en", "-t", "zh", "-o", str(ol_dir),
             "-c", str(suite_root / "tests" / "contract" / "fixtures" / "ol_config_hermetic.yaml")],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r2.returncode != 0:
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"OL: {r2.stderr[:200]}")
        ol_xlf = ol_dir / xlf_path.name
        if not ol_xlf.exists():
            ol_xlf = ol_dir / f"{src.stem}.xlf"
        if not ol_xlf.exists():
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"OL: no translated .xlf in {ol_dir}")

        orf_out = cell_dir / f"result.{outp}"
        r3 = subprocess.run(
            [str(py), "-m", "orf.cli", "apply-xliff", str(skeleton_path),
             "--xliff", str(ol_xlf),
             "--output", str(orf_out),
             "--format", outp, "--force"],
            capture_output=True, text=True, env=env,
            cwd=str(suite_root),  # suite#502: no member source tree
            timeout=cell_timeout,
        )
        if r3.returncode != 0:
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"ORF: {r3.stderr[:200]}")
        if not orf_out.exists():
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"ORF: no output at {orf_out}")
        defect = _artifact_defect(orf_out, outp)
        if defect:
            return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                              detail=f"ORF: {defect}")

    except subprocess.TimeoutExpired:
        return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0, detail="timeout")
    except Exception as e:
        return CellResult(inp, outp, "xliff", "fail", time.monotonic() - t0,
                          detail=f"{type(e).__name__}: {e}")

    return CellResult(inp, outp, "xliff", "pass", time.monotonic() - t0)


# ---------------------------------------------------------------------------
# Fixture corpus
# ---------------------------------------------------------------------------

#: Structure carriers shared by the enriched minimal fixtures. Each string is
#: a probe-verified survivor of real OPP extraction (2026-11-20 corpus probe,
#: 99-Tools/validation-scratch/omni-suite/nightly-20261120/): the runtime
#: guards can only turn corpus-dependent skips into real runs if these
#: structures actually reach the intermediate Markdown.
FIXTURE_GFM_TABLE = (
    "| col1 | col2 |\n"
    "|------|------|\n"
    "| a | b |\n"
    "| c | d |"
)
#: NOTE: the XLSX fixture must NOT carry a literal GFM table inside a cell.
#: ORF's xliff2xlsx splits trans-unit text on ``\s*\|\s*`` (xliff2xlsx.py:71)
#: and fail-closes (XLSX_MAP_MISMATCH) when a single-cell unit splits into
#: multiple segments — ANY pipe in a cell's own text trips it, spaces or not
#: (2026-11-20 实测：compact ``|a|b|`` form still splits 13 segments). The
#: MD path wants a separator row that only pipes can make, so the two
#: transports have conflicting corpus requirements and the xliff round-trip
#: wins; xlsx→csv (md) then skips honestly at the runtime guard.
FIXTURE_SRT_CUES = (
    "1\n"
    "00:00:01,000 --> 00:00:02,000\n"
    "Hello there.\n"
    "\n"
    "2\n"
    "00:00:02,500 --> 00:00:04,000\n"
    "Second cue line."
)
#: Multi-line fence form: only a REAL fenced code block survives OL's
#: translation layer (the FAKE translator shields proper ``` fences but
#: prefixes prose lines with "[zh] " and full-width punctuation, mangling
#: one-line fences so json.loads would fail). Carried by the newline-
#: preserving extractors (eml body, ipynb markdown cells); collapsing
#: extractors (docx/pptx/xlsx/epub/html/xml) cannot hold it, and those
#: →json cells then skip honestly at the runtime guard.
FIXTURE_JSON_FENCE = (
    "```json\n"
    '{"greeting": "Hello", "items": [1, 2, 3]}\n'
    "```"
)


def _write_minimal_fixture(inp: str, dest: Path) -> None:
    """Write a minimal valid file of the given input format.

    Fixtures are enriched where OPP extraction provably carries the
    structure through: native tables (docx/pptx/xlsx), literal GFM/SRT/JSON
    text (eml/ipynb/xml), and one-line JSON fences. Formats whose extractors
    collapse or drop a structure (pdf; html/epub tables) simply don't carry
    it — the runtime guards then skip those cells with their frozen corpus
    reasons instead of scoring a bogus artifact.
    """
    if inp == "docx":
        # Use python-docx if available
        try:
            from docx import Document
            d = Document()
            d.add_heading("Test", level=1)
            d.add_paragraph("Hello, world.")
            # Two DATA rows, not one: OL's FAKE translation prefixes the
            # header row ("[zh] | col1 | col2 |"), which md2csv's strict
            # pipe-boundary parser then skips as a non-row — with only one
            # data row left the converter hits its header-only branch and
            # writes an empty (bogus-PASS) CSV.
            t = d.add_table(rows=3, cols=2)
            t.cell(0, 0).text = "col1"
            t.cell(0, 1).text = "col2"
            t.cell(1, 0).text = "a"
            t.cell(1, 1).text = "b"
            t.cell(2, 0).text = "c"
            t.cell(2, 1).text = "d"
            d.save(str(dest))
            return
        except ImportError:
            pass
    if inp == "pptx":
        try:
            from pptx import Presentation
            from pptx.util import Inches
            p = Presentation()
            slide = p.slides.add_slide(p.slide_layouts[0])
            slide.shapes.title.text = "Test"
            table_slide = p.slides.add_slide(p.slide_layouts[5])
            table_slide.shapes.title.text = "Data"
            # Two DATA rows (see the docx comment): OL FAKE prefixes the
            # header row and md2csv skips it, leaving a header-only table.
            tbl = table_slide.shapes.add_table(
                3, 2, Inches(1), Inches(2), Inches(4), Inches(1.5)).table
            tbl.cell(0, 0).text = "col1"
            tbl.cell(0, 1).text = "col2"
            tbl.cell(1, 0).text = "a"
            tbl.cell(1, 1).text = "b"
            tbl.cell(2, 0).text = "c"
            tbl.cell(2, 1).text = "d"
            p.save(str(dest))
            return
        except ImportError:
            pass
    if inp == "xlsx":
        try:
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            ws.title = "Data"
            ws.append(["col1", "col2"])
            ws.append(["a", "b"])
            # Two data rows, cells carry NO pipes (see the FIXTURE_GFM_TABLE
            # note): a pipe anywhere in cell text fail-closes the xliff
            # xlsx round-trip (XLSX_MAP_MISMATCH).
            ws.append(["c", "d"])
            wb.save(str(dest))
            return
        except ImportError:
            pass
    if inp == "html":
        dest.write_text(
            "<!DOCTYPE html><html><body><h1>Test</h1>"
            "<p>Hello, world.</p></body></html>", encoding="utf-8"
        )
        return
    if inp == "csv":
        dest.write_text("col1,col2\na,b\nc,d\n", encoding="utf-8")
        return
    if inp == "json":
        dest.write_text('{"greeting": "Hello", "items": [1, 2, 3]}', encoding="utf-8")
        return
    if inp == "xml":
        dest.write_text(
            '<?xml version="1.0"?><root><title>Test</title>'
            "<items><item>Hello</item></items>"
            "<tabledata>" + FIXTURE_GFM_TABLE + "</tabledata>"
            "<cues>" + FIXTURE_SRT_CUES + "</cues>"
            "</root>",
            encoding="utf-8",
        )
        return
    if inp == "eml":
        dest.write_text(
            "From: test@example.com\n"
            "To: user@example.com\n"
            "Subject: Test\n"
            "Content-Type: text/plain; charset=utf-8\n\n"
            "Hello, world.\n\n"
            + FIXTURE_GFM_TABLE + "\n\n"
            + FIXTURE_SRT_CUES + "\n\n"
            + FIXTURE_JSON_FENCE + "\n",
            encoding="utf-8",
        )
        return
    if inp == "ipynb":
        try:
            import nbformat as nbf
            nb = nbf.v4.new_notebook()
            md_cell = nbf.v4.new_markdown_cell(
                source="# Test\n\nHello, world.\n\n"
                       + FIXTURE_GFM_TABLE + "\n\n"
                       + FIXTURE_SRT_CUES + "\n\n"
                       + FIXTURE_JSON_FENCE)
            nb.cells.append(md_cell)
            nbf.write(nb, str(dest))
            return
        except ImportError:
            pass
    if inp == "pdf":
        # Minimal valid single-page PDF (no external deps).
        dest.write_bytes(
            b"%PDF-1.4\n"
            b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
            b"/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>endobj\n"
            b"4 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
            b"5 0 obj<</Length 44>>stream\n"
            b"BT /F1 12 Tf 100 700 Td (Hello, world.) Tj ET\n"
            b"endstream endobj\n"
            b"xref\n0 6\n"
            b"0000000000 65535 f \n"
            b"0000000009 00000 n \n"
            b"0000000056 00000 n \n"
            b"0000000103 00000 n \n"
            b"0000000211 00000 n \n"
            b"0000000262 00000 n \n"
            b"trailer<</Size 6/Root 1 0 R>>\n"
            b"startxref\n356\n%%EOF\n"
        )
        return
    if inp == "epub":
        # Build a minimal valid EPUB via zipfile
        import zipfile
        mimetype = b"application/epub+zip"
        container = (
            b"<?xml version='1.0' encoding='UTF-8'?>\n"
            b"<container version='1.0' "
            b"xmlns='urn:oasis:names:tc:opendocument:xmlns:container'>\n"
            b"<rootfiles><rootfile full-path='OEBPS/content.opf' "
            b"media-type='application/oebps-package+xml'/></rootfiles>\n"
            b"</container>"
        )
        opf = (
            b"<?xml version='1.0' encoding='UTF-8'?>\n"
            b"<package xmlns='http://www.idpf.org/2007/opf' version='3.0' "
            b"xmlns:dc='http://purl.org/dc/elements/1.1/'>\n"
            b"<metadata><dc:title>Test</dc:title></metadata>\n"
            b"<manifest>"
            b"<item id='c1' href='c1.xhtml' media-type='application/xhtml+xml'/>"
            b"</manifest>\n"
            b"<spine><itemref idref='c1'/></spine>\n"
            b"</package>"
        )
        ch = (
            b"<?xml version='1.0' encoding='UTF-8'?>\n"
            b"<html xmlns='http://www.w3.org/1999/xhtml'>"
            b"<body><h1>Test</h1><p>Hello.</p></body></html>"
        )
        # Fixed timestamp (2020-01-01 00:00:00) for deterministic ZIP metadata.
        # Without this, zipfile embeds the current time and the fixture differs
        # between runs, breaking equivalence checks.
        fixed_dt = (2020, 1, 1, 0, 0, 0)
        def _zi(name: str) -> zipfile.ZipInfo:
            zi = zipfile.ZipInfo(name)
            zi.date_time = fixed_dt
            zi.compress_type = zipfile.ZIP_DEFLATED
            return zi
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(_zi("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
            zf.writestr(_zi("META-INF/container.xml"), container)
            zf.writestr(_zi("OEBPS/content.opf"), opf)
            zf.writestr(_zi("OEBPS/c1.xhtml"), ch)
        return
    # Fallback: write a small text file (will fail format detection but
    # gives a clear error)
    dest.write_text("placeholder", encoding="utf-8")


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _is_real_conversion(c: CellResult, real_pandoc: bool = False) -> bool:
    """True when the cell's output came from a real converter, not the fake-pandoc seam.

    ``_cell_env()`` exports ``OMNI_TEST_FAKE_PANDOC=1`` unless ``--real-pandoc``
    is given, and ORF swaps pandoc for a fixed-template stub in that mode. A
    fidelity score taken against a stub measures nothing (e2e#429), so the
    report has to say which is which — otherwise a reader sees 149 PASS and
    assumes real conversions.

    With ``real_pandoc=True`` the seam is off, so a cell that actually ran
    (``pass``/``fail``) used the real converter regardless of output format.
    A skipped cell produced no artifact and is never a real conversion. The
    default keeps the old output-format-based verdict unchanged.
    """
    if real_pandoc:
        return c.status != "skip"
    return c.path == "xliff" or _AVAIL_MAP.get(c.outp) != "pandoc"


def _append_cell_jsonl(out_dir: Path, cell: CellResult) -> None:
    """Append one finished cell to ``cells.jsonl`` (e2e#431).

    The full run is ~100 minutes and routinely wrapped in ``timeout``, so a
    kill between cells used to discard every completed cell: ``matrix.md`` is
    only written after the whole loop. One JSON line per cell means a killed
    run still leaves its results on disk, and they can be re-rendered without
    re-running the cells.

    Best-effort by design: a write failure must never take down a matrix run.
    """
    record = {
        "inp": cell.inp,
        "outp": cell.outp,
        "path": cell.path,
        "status": cell.status,
        "duration_s": round(cell.duration_s, 2),
        "fidelity": cell.fidelity,
        "detail": cell.detail,
        "skip_reason": cell.skip_reason,
    }
    try:
        with open(out_dir / "cells.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass


def _load_cells_jsonl(path: Path) -> list[CellResult]:
    """Rebuild CellResult objects from an interrupted run's ``cells.jsonl``.

    Lets a killed run be re-rendered without paying the 100-minute cost again
    (e2e#431). Malformed lines are skipped rather than aborting: a run killed
    mid-write can leave a truncated final line.
    """
    cells: list[CellResult] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        cells.append(CellResult(
            inp=rec.get("inp", ""),
            outp=rec.get("outp", ""),
            path=rec.get("path", ""),
            status=rec.get("status", "fail"),
            duration_s=float(rec.get("duration_s") or 0.0),
            fidelity=float(rec.get("fidelity") or 0.0),
            detail=rec.get("detail", "") or "",
            skip_reason=rec.get("skip_reason", "") or "",
        ))
    return cells


def _render_markdown(result: MatrixResult, real_pandoc: bool = False) -> str:
    real_n = sum(
        1 for c in result.cells
        if c.status == "pass" and _is_real_conversion(c, real_pandoc)
    )
    stub_n = sum(
        1 for c in result.cells
        if c.status == "pass" and not _is_real_conversion(c, real_pandoc)
    )
    lines = [
        "# Format Matrix Verifier",
        "",
        f"**Cells**: {len(result.cells)} | "
        f"**Pass**: {result.passed} | "
        f"**Skip**: {result.skipped} | "
        f"**Fail**: {result.failed} | "
        f"**Duration**: {result.total_duration_s:.1f}s",
        "",
    ]
    if real_pandoc:
        lines += [
            f"> **Real pandoc run** (`--real-pandoc`, `OMNI_TEST_FAKE_PANDOC` is unset): "
            f"{real_n} passing cell(s) used a real converter (`Real` = `yes`) and their "
            f"fidelity scores are meaningful.",
            "",
        ]
    else:
        lines += [
            f"> **Pandoc-backed outputs run against a fake seam** "
            f"(`OMNI_TEST_FAKE_PANDOC=1`, see `_cell_env()`): {stub_n} passing cell(s) verify "
            f"pipeline wiring only — their `Real` column is `no` and any fidelity score is "
            f"meaningless (e2e#429). {real_n} passing cell(s) used a real converter (`Real` = "
            f"`yes`) and their scores are meaningful.",
            "",
        ]
    lines += [
        "| Path | Input | Output | Status | Time | Real | Fid | Detail |",
        "|-------|-------|--------|--------|------|------|-----|--------|",
    ]
    for c in result.cells:
        d = c.detail or c.skip_reason
        real = "yes" if _is_real_conversion(c, real_pandoc) else "no"
        fid = f"{c.fidelity:.2f}" if c.fidelity else "—"
        lines.append(
            f"| {c.path} | {c.inp} | {c.outp} | {c.status.upper()} | "
            f"{c.duration_s:.1f}s | {real} | {fid} | {d[:50]} |"
        )
    lines.append("")
    if result.failed:
        lines.append(f"## ❌ {result.failed} cell(s) failed")
    else:
        lines.append("## ✅ All non-skipped cells pass")
    return "\n".join(lines)


def _render_json(result: MatrixResult) -> str:
    return json.dumps(result.to_dict(), indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--suite-root", type=Path, default=Path.cwd())
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="Where to write the per-cell artifacts. Default: test_artifacts/format_matrix/<timestamp>")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of markdown")
    parser.add_argument(
        "--from-jsonl", type=Path, default=None, metavar="DIR",
        help="Re-render matrix.md from an interrupted run's DIR/cells.jsonl "
             "instead of running cells (e2e#431)",
    )
    parser.add_argument("--subset", type=str, default=None,
                        help="Comma-separated input formats to test (e.g. 'docx,pptx'). "
                             "Default: full matrix.")
    parser.add_argument("--path-filter", choices=["md", "xliff", "both"], default="both",
                        help="Which path(s) to test. Default: both.")
    parser.add_argument("--timeout", type=int, default=120, help="Per-cell timeout (seconds)")
    parser.add_argument("--parallel", type=int, default=1,
                        help="Run N cells concurrently (thread pool). Default: 1 (sequential).")
    parser.add_argument("--corpus", choices=["minimal", "real"], default="minimal",
                        help="Fixture source: 'minimal' = hand-crafted tiny files; "
                             "'real' = test_corpus/ with tables, images, complex formatting.")
    parser.add_argument("--real-llm", action="store_true",
                        help="Disable the OMNI_TEST_FAKE_LLM seam: call the real LLM. "
                             "Needed for any content-quality measurement (the fake echoes "
                             "the source with a '[zh] ' prefix, which breaks markdown tables).")
    parser.add_argument("--real-pandoc", action="store_true",
                        help="Disable the OMNI_TEST_FAKE_PANDOC seam: run real pandoc. "
                             "Without it, docx/odt/epub/rtf/icml outputs are a fixed "
                             "template unrelated to the input (e2e#429).")
    parser.add_argument("--fidelity", action="store_true",
                        help="Compute content fidelity scores (text/table/image preservation) "
                             "after each successful cell. Requires --corpus real for meaningful scores.")
    parser.add_argument("--skip-preflight", action="store_true",
                        help="Bypass the environment gate (e2e#105). Only useful when you "
                             "deliberately want the per-cell verdicts from an incomplete "
                             "environment, e.g. to inspect which cells skip.")
    parser.add_argument(
        "--allow-missing-deps", action="store_true",
        help="Exit 0 even when every selected cell was skipped for a missing "
             "optional dependency (default: that run exits 2). Use it when the "
             "subset you asked for is intentionally dependency-free.",
    )
    parser.add_argument(
        "--python", type=Path, default=None,
        help="Interpreter the cells run under (default: auto-select .venv_ol/.venv_win). "
             "Availability is probed against this interpreter.",
    )
    args = parser.parse_args()

    # Re-render path: an interrupted run already paid the cell cost, so
    # rebuilding the report must not re-run anything (e2e#431).
    if args.from_jsonl is not None:
        src_dir = args.from_jsonl.resolve()
        jsonl = src_dir / "cells.jsonl"
        if not jsonl.exists():
            print(f"ERROR: {jsonl} not found", flush=True)
            return 2
        rebuild = MatrixResult()
        rebuild.cells = _load_cells_jsonl(jsonl)
        rebuild.total_duration_s = sum(c.duration_s for c in rebuild.cells)
        md_path = src_dir / "matrix.md"
        md_path.write_text(
            _render_markdown(rebuild, real_pandoc=args.real_pandoc), encoding="utf-8")
        print(f"Re-rendered {len(rebuild.cells)} cells "
              f"(pass={rebuild.passed} skip={rebuild.skipped} fail={rebuild.failed})")
        print(f"Report: {md_path}")
        return 0 if rebuild.failed == 0 else 1

    suite_root: Path = args.suite_root.resolve()

    # Environment gate (e2e#105): without it a half-installed venv turns all
    # 195 cells red and sends the nightly loop to debug cells that were never
    # broken. Refuse to emit a matrix, and name the interpreter probed.
    interpreter = (
        args.python.resolve() if args.python is not None
        else _select_interpreter(suite_root)
    )
    cell_env = _cell_env(suite_root, real_llm=args.real_llm, real_pandoc=args.real_pandoc)
    # Availability must answer for the interpreter the cells run under, not
    # for whatever launched this script (e2e#499): probing the launcher made a
    # mismatched run report 15 SKIPs and exit 0.
    refresh_availability(interpreter, cell_env)

    cells = list(FULL_MATRIX)
    if args.path_filter == "md":
        cells = [c for c in cells if c[2] == "md"]
    elif args.path_filter == "xliff":
        cells = [c for c in cells if c[2] == "xliff"]
    if args.subset:
        wanted = {s.strip() for s in args.subset.split(",") if s.strip()}
        cells = [c for c in cells if c[0] in wanted]

    missing = (
        [] if args.skip_preflight
        else preflight(interpreter, cell_env)
    )
    print(f"Interpreter: {interpreter}")
    if missing:
        print(
            f"\n环境不可用，退出（不产出矩阵）：{interpreter}\n"
            f"  缺模块：{', '.join(missing)}\n"
            f"  这不是格式矩阵的差距，是环境问题。在这种解释器下每一格都会\n"
            f"  走到子进程再失败（实测 128 fail / 0 pass 的全假红）。\n"
            f"  修法：用装了 OPP/OL/ORF 三件套的 .venv_ol 解释器重跑，详见 SETUP.md。\n"
            f"  确实要在这个环境里跑（例如只想看哪些格子会 skip）：加 --skip-preflight。",
            file=sys.stderr,
        )
        return 2

    if args.out_dir is None:
        out_dir = suite_root / "test_artifacts" / "format_matrix" / time.strftime("%Y%m%d-%H%M%S")
    else:
        out_dir = args.out_dir.resolve() if args.out_dir.is_absolute() else (Path.cwd() / args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_root = out_dir / "cells"
    tmp_root.mkdir(exist_ok=True)

    result = MatrixResult()
    t0 = time.monotonic()

    if args.parallel <= 1:
        for inp, outp, path in cells:
            c = _run_one_cell(suite_root, inp, outp, path, tmp_root,
                              corpus_mode=args.corpus, fidelity_enabled=args.fidelity,
                              real_llm=args.real_llm, real_pandoc=args.real_pandoc,
                              cell_timeout=args.timeout)
            result.cells.append(c)
            _append_cell_jsonl(out_dir, c)
            fid_str = f"  fid={c.fidelity:.2f}" if c.fidelity else ""
            print(f"  {c.inp} → {c.outp}: {c.status.upper()} ({c.duration_s:.1f}s){fid_str}"
                  f"{'  ' + c.detail if c.detail else ''}"
                  f"{'  [' + c.skip_reason + ']' if c.skip_reason else ''}",
                  flush=True)
    else:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=args.parallel) as pool:
            futures = {
                pool.submit(_run_one_cell, suite_root, inp, outp, path, tmp_root,
                            args.corpus, args.fidelity, args.real_llm,
                            args.real_pandoc, args.timeout): (inp, outp, path)
                for inp, outp, path in cells
            }
            cell_results: dict[tuple[str, str, str], CellResult] = {}
            for fut in as_completed(futures):
                inp, outp, path = futures[fut]
                try:
                    c = fut.result()
                except Exception as e:
                    c = CellResult(inp, outp, path, "fail", 0.0, detail=f"runner exception: {e}")
                cell_results[(inp, outp, path)] = c
                _append_cell_jsonl(out_dir, c)
                print(f"  {c.inp} → {c.outp}: {c.status.upper()} ({c.duration_s:.1f}s)"
                      f"{'  ' + c.detail if c.detail else ''}"
                      f"{'  [' + c.skip_reason + ']' if c.skip_reason else ''}",
                      flush=True)
            for inp, outp, path in cells:
                if (inp, outp, path) in cell_results:
                    result.cells.append(cell_results[(inp, outp, path)])
    result.total_duration_s = time.monotonic() - t0

    md_path = out_dir / "matrix.md"
    md_path.write_text(
        _render_markdown(result, real_pandoc=args.real_pandoc), encoding="utf-8")
    if args.json:
        json_path = out_dir / "matrix.json"
        json_path.write_text(_render_json(result), encoding="utf-8")
        print(f"\nJSON: {json_path}")
    print(f"\nReport: {md_path}")
    missing_cells, missing_modules = _missing_dep_skips(result)
    module_list = f"  [{', '.join(missing_modules)}]" if missing_modules else ""
    print(f"Skipped (missing deps): {missing_cells}{module_list}")
    exit_code = _missing_deps_exit_code(
        result, allow_missing_deps=args.allow_missing_deps)
    if exit_code == 2:
        print(
            f"No cell could run: interpreter {interpreter} is missing "
            f"{', '.join(missing_modules)}; re-run with --python <usable python>",
            file=sys.stderr,
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
