"""CI must install OPP's load-bearing HTML dep — e2e#148.

``contract-tests.yml`` used to install OPP as ``-e ./Omni_Pre_Processor``, with
no extras. But ``markdownify`` lives in OPP's optional ``web`` extra, so a bare
editable install does not have it. Since suite#502 the suite consumes the
published ``omni-pre-processor`` wheel instead of a clone, and the workflow has
to name ``markdownify`` explicitly next to ``-e ".[dev]"`` — same gap, new form.

That is invisible in the common case, because OPP's HTML extractor does not
fail when the import is missing — it degrades. ``html_to_markdown()`` returns
the *raw HTML* instead of Markdown, the raw markup is then parsed as if it
were Markdown, and the resulting paragraph text still carries its tags. The
skeleton builder matches paragraph text against the DOM text of the original
document; markup-contaminated text matches nothing, ``matched == 0``, and
``_generate_skeleton_html`` returns ``None``. No paragraphs-with-anchors means
no ``skeleton.zip``, so OPP's ``extract_document`` returns no
``skeleton_path``, so the ``html -> html (xliff)`` matrix cell FAILs.

The symptom points away from the cause. It reads as a missing OPP capability —
the CLI channel passes locally while the MCP channel fails — which is how this
became "OPP does not support HTML skeletons" instead of "CI is missing a
package". Reproduced exactly: with the import blocked, the fixture's two
blocks collapse to the single glued paragraph ``htmlTestHello, world.``,
byte-identical to the CI log; with it present, the cell passes and the
skeleton zip carries one ``data-trans-unit-id`` anchor per block.

``markdownify`` is the whole fix. Its two siblings in the same extra are
excluded on purpose, and the second test pins that: ``readability-lxml``
degrades low-content HTML (see below), and ``docling`` is heavy and optional.

Editing this workflow file does not trigger ``contract-tests.yml`` for its own
edits unless the path filters match, and a green run would not have shown the
missing package either — the job simply executes with whatever it installed.
So assert the invariant structurally: if a future change really does need OPP
installed without ``markdownify``, this test fails and forces the author to
delete the assertion deliberately and explain why in the same commit.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "contract-tests.yml"

#: How the thing that brings OPP in gets installed.
#:
#: suite#502 (decoupling) changed the *form*: OPP is no longer cloned into the
#: workspace and installed editable — the suite consumes the published
#: ``omni-pre-processor==0.10.0`` wheel, which ``-e ".[dev]"`` pulls from PyPI.
#: The *invariant* this file guards is unchanged: whichever install line brings
#: OPP in must carry ``markdownify`` and must not carry ``docling``. So the
#: anchor moved from the editable path to the suite's own extra.
OPP_EDITABLE = '-e ".[dev]"'

#: e2e#502 split: the install moved out of `contract-tests.yml` into
#: `scripts/ci_install_suite.sh`, so the workflow step now reads
#: ``bash scripts/ci_install_suite.sh --pip markdownify readability-lxml``.
#: The invariant is unchanged — whatever brings OPP in must carry markdownify
#: and must not carry docling — so a script invocation counts as an OPP install
#: step, and the extras passed on that line are what get inspected.
OPP_INSTALL_VIA_SCRIPT = "ci_install_suite.sh"

#: The load-bearing import. ``html_to_markdown()`` returns raw HTML without it,
#: the markup is then parsed as if it were Markdown, and the resulting
#: paragraphs carry their tags.
REQUIRED_HTML_DEPS = ("markdownify",)

#: Same optional ``web`` extra, deliberately not installed. docling is heavy and
#: OPP falls back to readability without it, so nothing is lost by leaving it out.
#:
#: readability-lxml was on this list until OPP#100 and has been removed: the
#: reason it was excluded no longer holds. It used to empty the extraction of
#: any multi-page PDF, which is what made 12 ``pdf -> * (md)`` matrix cells red.
#: ``PDF2HTMLExtractor`` now passes ``use_readability=False`` because it knows
#: its own markup is machine-generated, so those cells pass with the library
#: installed — verified across the full 201-cell matrix with readability-lxml
#: 0.8.4.1 present. Keeping it installed matters: readability IS still the path
#: for authored web-page HTML (``pipeline.py`` constructs the default
#: extractor for ``FormatType.HTML``), so excluding it would leave that path
#: untested while testing nothing in exchange.
FORBIDDEN_HTML_DEPS = ("docling",)


def _opp_install_steps() -> list[tuple[str, str]]:
    """(job, install command) for every step that brings OPP in.

    Two accepted forms: the inline ``pip install ... -e ".[dev]"`` (or the older
    explicit ``-e ./Omni_Pre_Processor``) and the extracted
    ``scripts/ci_install_suite.sh`` call. In both, the load-bearing fact is that
    the step names OPP's HTML deps, so the command line itself is what gets
    inspected.
    """
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    found = []
    for job_name, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            for line in str(step.get("run", "")).splitlines():
                inline = "pip install" in line and OPP_EDITABLE in line
                via_script = OPP_INSTALL_VIA_SCRIPT in line
                if inline or via_script:
                    found.append((job_name, line.strip()))
    return found


def test_workflow_installs_opp_at_all():
    """Guard the guard: if OPP moves or the install form changes, revisit this."""
    steps = _opp_install_steps()
    assert steps, (
        f"no step in {WORKFLOW.name} pip-installs {OPP_EDITABLE}. Either the "
        f"workflow was restructured or this test is stale -- update this test "
        f"to match, do not delete it."
    )


def test_opp_installs_carry_html_capable_deps():
    """Every OPP install must bring the deps its HTML extractor silently needs."""
    offenders = [
        f"{job}: {cmd}"
        for job, cmd in _opp_install_steps()
        if [dep for dep in REQUIRED_HTML_DEPS if not re.search(rf"\b{dep}\b", cmd)]
    ]
    assert not offenders, (
        "OPP's HTML extractor degrades silently without markdownify and "
        "readability-lxml: blocks collapse into one markup-contaminated "
        "paragraph, the skeleton text match finds nothing, no skeleton.zip is "
        "produced, and `extract_document` returns no `skeleton_path` — which "
        "surfaces as the html -> html (xliff) cell failing for reasons that "
        "look like a missing OPP capability (e2e#148). docling stays optional: "
        "OPP falls back to readability without it, and that path works.\n"
        f"installs missing the deps: {offenders}"
    )


def test_opp_installs_exclude_degrading_html_deps():
    """docling must stay out: heavy, and OPP works without it."""
    offenders = [
        f"{job}: {dep}"
        for job, cmd in _opp_install_steps()
        for dep in FORBIDDEN_HTML_DEPS
        if re.search(rf"\b{dep}\b", cmd)
    ]
    assert not offenders, (
        "docling is the third member of OPP's optional `web` extra and by far the "
        "heaviest (it pulls a full document-AI stack). OPP degrades cleanly to "
        "readability without it, so installing it buys no coverage and costs CI "
        "time. Note readability-lxml was removed from this list in the same change "
        "that added it back to the workflow: OPP#100 stopped PDF2HTMLExtractor "
        "from routing its own machine-generated HTML through readability, which "
        "was the only thing that made those 12 pdf cells red.\n"
        f"forbidden deps installed: {offenders}"
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
