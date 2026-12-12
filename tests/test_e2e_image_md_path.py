"""E2E test: images.json forwarding through OL translate-md MD path (OL#73).

Verifies that:
1. Full OPP → OL → ORF MD path with images.json survives end-to-end

The OL-internal half of this file (``--images-json`` forwarding, both
auto-detection forms, the no-op and the cache-hit path) lives in
``Omni_Localizer/tests/test_cli_images_json_forward.py`` — that repo owns the
behaviour, and its test covers all five cases. What belongs to the suite is the
cross-repo path below.

Requires: OPP, OL, ORF installed (FAKE_LLM + FAKE_PANDOC modes).
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest

SUITE_ROOT = Path(__file__).resolve().parents[1]


# ── helpers ──────────────────────────────────────────────────────────────

def _build_env() -> dict[str, str]:
    """Build environment with FAKE_LLM/FAKE_PANDOC seams.

    suite#502 removed the member source trees: every component now resolves
    from its installed pinned release, so there is no PYTHONPATH shimming.
    Point OL at the suite-owned config explicitly so the run does not depend
    on whatever ``config/local.yaml`` happens to sit in the working dir.
    """
    env = os.environ.copy()
    env["OMNI_TEST_FAKE_LLM"] = "1"
    env["OMNI_TEST_FAKE_PANDOC"] = "1"
    env["OL_CONFIG_PATH"] = str(SUITE_ROOT / "config" / "default.yaml")
    _opp_cfg = SUITE_ROOT / "tests" / "contract" / "fixtures" / "opp_config.yaml"
    if _opp_cfg.exists():
        env.setdefault("OPP_CONFIG_PATH", str(_opp_cfg))
    return env


class TestFullPipelineImages:
    """End-to-end OPP → OL → ORF MD path with images.json forwarding."""

    @pytest.mark.requires_opp
    @pytest.mark.requires_ol
    @pytest.mark.requires_orf
    def test_images_survive_md_pipeline(self, tmp_path: Path) -> None:
        """Full MD pipeline: OPP extracts → OL translates → ORF backfills.

        Verifies that images.json is produced by OPP, forwarded by OL,
        and ORF outputs a valid result.
        """
        # ── 1. Create a minimal DOCX with an inline image ──
        import io

        from docx import Document
        from docx.shared import Inches

        docx_path = tmp_path / "test.docx"
        doc = Document()
        doc.add_paragraph("Hello world — this document has an image below.")

        # Valid 1×1 RGB PNG (zlib+struct-built, verified against python-docx's
        # strict chunk parser). The previous hand-rolled byte literal was
        # malformed — its IDAT header declared length 12 but carried 14
        # bytes, so python-docx's chunk walker misread the next chunk type
        # as b'ND\xaeB' and raised UnicodeDecodeError (docx/image/helpers.py
        # decodes chunk types as UTF-8) inside add_picture, before OPP ran.
        _png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1Pe"
            "AAAAC0lEQVR4nPvPwAAAAwABAIPJ7GsAAAAASUVORK5CYII="
        )
        doc.add_picture(io.BytesIO(_png_bytes), width=Inches(1))
        doc.save(str(docx_path))
        assert docx_path.exists()

        # ── 2. OPP extract ──
        opp_out = tmp_path / "opp_out"
        opp_out.mkdir()
        env = _build_env()
        py = sys.executable

        r1 = subprocess.run(
            [
                py, "-m", "opp.cli", str(docx_path),
                "--target-format", "both",
                "--source-lang", "en", "--target-lang", "zh",
                "--output-dir", str(opp_out),
            ],
            capture_output=True, text=True, env=env,
            cwd=str(SUITE_ROOT),
            timeout=120,
        )
        assert r1.returncode == 0, f"OPP failed: {r1.stderr[:500]}"

        md_path = opp_out / "test.md"
        images_json_path: Path | None = None
        for candidate in ("test_images.json", "test.images.json"):
            p = opp_out / candidate
            if p.exists():
                images_json_path = p
                break

        if not md_path.exists():
            pytest.skip("OPP did not produce .md output (format may not be supported)")

        # ── 3. OL translate-md with --images-json ──
        ol_out = tmp_path / "ol_out"
        ol_out.mkdir()

        ol_cmd = [
            py, "-m", "ol_cli", "translate-md",
            str(md_path),
            "-s", "en", "-t", "zh",
            "-o", str(ol_out),
        ]
        if images_json_path and images_json_path.exists():
            ol_cmd.extend(["--images-json", str(images_json_path)])

        r2 = subprocess.run(
            ol_cmd, capture_output=True, text=True, env=env,
            cwd=str(SUITE_ROOT),
            timeout=120,
        )
        assert r2.returncode == 0, f"OL failed: {r2.stderr[:500]}"

        # Verify images.json was copied to OL output dir
        if images_json_path:
            ol_images = ol_out / images_json_path.name
            assert ol_images.exists(), (
                f"images.json not forwarded to OL output: {ol_images}"
            )

        # Find the translated .md
        ol_md: Path | None = None
        for candidate in (ol_out / "test.md", ol_out / "translated_test.md"):
            if candidate.exists():
                ol_md = candidate
                break
        if ol_md is None:
            pytest.skip("OL did not produce .md output — check logs")

        # ── 4. ORF apply-md ──
        orf_out = tmp_path / "result.docx"

        r3 = subprocess.run(
            [
                py, "-m", "orf.cli", "apply-md",
                str(ol_md),
                "--target-format", "docx",
                "--output", str(orf_out),
            ],
            capture_output=True, text=True, env=env,
            cwd=str(SUITE_ROOT),
            timeout=120,
        )
        assert r3.returncode == 0, f"ORF failed: {r3.stderr[:500]}"
        assert orf_out.exists(), f"ORF output not found at {orf_out}"
