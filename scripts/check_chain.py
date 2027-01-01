#!/usr/bin/env python3
"""七面跨仓链（ch-1..ch-4）真断言：OPP → OL → ORF。

为什么单仓全绿还不够：链上的失败模式是「单仓能跑、合起来断」——
OL#255 编排有两份实现、ORF#101 单格失败拉死 MCP server、e2e#507 CLI/MCP 假红。
链格的验收对象是**产物**（三级中间产物 + 终产物结构），不是退出码。

四种 cell（owner 12-13 裁定：链格 fake-LLM 断言 + 每周真模型抽验 1 次）：

  ch-1  OPP extract(docx→md) → OL translate-md(fake)  两级产物存在、译文非空
  ch-2  OL 译后 md → ORF apply-md(docx)  重开 docx，document.xml 有 <w:tbl>
  ch-3  OPP → OL → ORF 全链  三级产物都在且非空；上游失败整链 abort，不报成功
  ch-4  3 格式（docx/pptx/html）批走全链 + docx XLIFF 路径表格单元格不丢 +
        单格失败不拉死后续

退出码：0 全过；1 有红；127 环境缺失（仓 / .venv/bin 找不到）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from _venvbin import resolve_bin

WORKSPACE = Path(
    os.environ.get("E2E_WORKSPACE")
    or Path(os.environ.get("HERMES_WORKSPACE", "/mnt/d/Hermes-Workspace")) / "01-Projects"
)

HEADING = "Demo Note"
CODE = "verbatim_code"
URL = "https://example.com"
CELLS = ["Alpha Cell", "Beta Cell", "Gamma Cell", "Delta Cell"]
FAKE = {"OMNI_TEST_FAKE_LLM": "1", "OL_LLM_ENGINE": "llm"}

MD = """# Demo Note

The formatter keeps inline markup such as `verbatim_code` and https://example.com intact.

| Alpha Cell | Beta Cell |
|------------|-----------|
| Gamma Cell | Delta Cell |
"""

BUILDER = """
import sys
from docx import Document
dest = sys.argv[1]
doc = Document()
doc.add_heading("Demo Note", level=1)
doc.add_paragraph("Intro has inline `verbatim_code` and https://example.com link.")
t = doc.add_table(rows=2, cols=2)
cells = [["Alpha Cell", "Beta Cell"], ["Gamma Cell", "Delta Cell"]]
for r in range(2):
    for c in range(2):
        t.cell(r, c).text = cells[r][c]
doc.save(dest)
print(dest)
"""

DOCX_READER = r"""
import json, sys, zipfile
from docx import Document
p = sys.argv[1]
z = zipfile.ZipFile(p)
xml = z.read("word/document.xml").decode("utf-8")
d = Document(p)
tables = [[[c.text for c in r.cells] for r in t.rows] for t in d.tables]
paras = [p.text for p in d.paragraphs]
print(json.dumps({"has_tbl": "<w:tbl" in xml, "tables": tables, "paras": paras}))
"""


def _tools():
    out = {}
    for key, name in (("opp", "Omni_Pre_Processor"), ("ol", "Omni_Localizer"), ("orf", "Omni_Re_Formatter")):
        repo = WORKSPACE / name
        if not (repo / "pyproject.toml").is_file():
            return None, f"repo not found: {repo}"
        exe = resolve_bin(repo, key)
        py = resolve_bin(repo, "python")
        if exe is None:
            return None, f"{repo / '.venv' / 'bin' / key} missing"
        if py is None:
            return None, f"{repo / '.venv' / 'bin' / 'python'} missing"
        out[key] = {"repo": repo, "bin": exe, "py": py}
    return out, None


def _run(argv, cwd, timeout, extra_env=None):
    env = dict(os.environ)
    for noisy in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"):
        env.pop(noisy, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True, timeout=timeout, env=env
    )


def _payload(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {}
    try:
        d = json.loads(text)
        return d if isinstance(d, dict) else {}
    except json.JSONDecodeError:
        pass
    for i in range(len(text) - 1, -1, -1):
        if text[i] == "{":
            try:
                d = json.loads(text[i:])
                return d if isinstance(d, dict) else {}
            except json.JSONDecodeError:
                continue
    return {}


def _cmd_json(proc) -> dict:
    return _payload(proc.stdout) or _payload(proc.stderr)


def _build_docx(py: Path, dest: Path, timeout: float) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    p = _run([py, "-c", BUILDER, dest], dest.parent, timeout)
    return p.returncode == 0 and dest.is_file()


def _docx_facts(py: Path, docx: Path, timeout: float) -> dict:
    p = _run([py, "-c", DOCX_READER, docx], docx.parent, timeout)
    if p.returncode != 0:
        return {}
    return _payload(p.stdout)


_LANG_TAG = re.compile(r"^\[[A-Za-z-]+\]\s+")


def _cell_text(cell) -> str:
    """Normalize a cell: strip a leading fake-LLM target-language tag such as `[zh] `."""
    return _LANG_TAG.sub("", str(cell).strip()).strip()


def _has_expected_table(facts: dict) -> bool:
    """至少一张表是 2x2，且单元格（归一化后）逐格等于 Alpha/Beta/Gamma/Delta。"""
    want = [CELLS[:2], CELLS[2:]]
    for table in facts.get("tables") or []:
        got = [[_cell_text(cell) for cell in row] for row in table or []]
        if got == want:
            return True
    return False


def _chars(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def _opp_md(t: dict, src: Path, out_md: Path, timeout: float):
    p = _run([t["opp"]["bin"], src, "-o", out_md, "--target-format", "md", "--json", "--no-cache"], out_md.parent, timeout)
    return p, _cmd_json(p)


def _opp_xlf(t: dict, src: Path, outdir: Path, timeout: float):
    p = _run(
        [
            t["opp"]["bin"], src, "--target-format", "xlf",
            "--source-lang", "en", "--target-lang", "zh",
            "--output-dir", outdir, "--json", "--no-cache",
        ],
        outdir.parent, timeout,
    )
    return p, _cmd_json(p)


def _ol_md(t: dict, src: Path, outdir: Path, timeout: float):
    p = _run(
        [t["ol"]["bin"], "translate-md", src, "-o", outdir, "-s", "en", "-t", "zh", "--no-cache", "--json"],
        outdir.parent, timeout, FAKE,
    )
    return p, _cmd_json(p)


def _ol_xliff(t: dict, src: Path, outdir: Path, timeout: float):
    p = _run(
        [t["ol"]["bin"], "translate-xliff", src, "-o", outdir, "-s", "en", "-t", "zh", "--no-cache", "--json"],
        outdir.parent, timeout, FAKE,
    )
    return p, _cmd_json(p)


def _orf_md(t: dict, src: Path, target: str, out: Path, timeout: float):
    p = _run([t["orf"]["bin"], "apply-md", src, "-t", target, "-o", out, "--json"], out.parent, timeout)
    return p, _cmd_json(p)


def _orf_xliff(t: dict, skeleton: Path, xlf: Path, out: Path, fmt: str, timeout: float):
    p = _run(
        [t["orf"]["bin"], "apply-xliff", skeleton, "-x", xlf, "-o", out, "-f", fmt, "--json"],
        out.parent, timeout,
    )
    return p, _cmd_json(p)


def _ol_out_file(payload: dict, outdir: Path, src: Path) -> Path:
    f = payload.get("output_file")
    if f:
        return Path(f)
    return outdir / src.name


def _ok(payload: dict) -> bool:
    return payload.get("success") is True


def _finish(res: dict) -> dict:
    res["red"] = [k for k, v in res.get("checks", {}).items() if not v]
    res["ok"] = not res["red"]
    res["code"] = 0 if res["ok"] else 1
    return res


def cell_ch1(t: dict, work: Path, timeout: float) -> dict:
    res = {"schema": "chain/v1", "cell": "ch-1", "checks": {}, "artifacts": {}}
    d = work / "ch1"
    d.mkdir(parents=True, exist_ok=True)
    src = d / "src.docx"
    built = _build_docx(t["opp"]["py"], src, timeout)
    opp_md = d / "opp.md"
    p_opp, pay_opp = _opp_md(t, src, opp_md, timeout) if built else (None, {})
    opp_text = opp_md.read_text(encoding="utf-8", errors="replace") if opp_md.is_file() else ""
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p_ol, pay_ol = _ol_md(t, opp_md, ol_out, timeout) if opp_text.strip() else (None, {})
    ol_file = _ol_out_file(pay_ol, ol_out, opp_md)
    ol_text = ol_file.read_text(encoding="utf-8", errors="replace") if ol_file.is_file() else ""

    c = res["checks"]
    c["fixture_built"] = built
    c["opp_cli_ok"] = bool(p_opp) and p_opp.returncode == 0 and _ok(pay_opp)
    c["opp_md_nonempty"] = _chars(opp_text) > 0
    c["ol_cli_ok"] = bool(p_ol) and p_ol.returncode == 0 and _ok(pay_ol)
    c["ol_md_nonempty"] = _chars(ol_text) > 0
    c["translated"] = ("[zh]" in ol_text) and (ol_text != opp_text)
    res["artifacts"] = {"opp_md": str(opp_md), "ol_md": str(ol_file)}
    res["chars"] = {"opp": _chars(opp_text), "ol": _chars(ol_text)}
    return _finish(res)


def cell_ch2(t: dict, work: Path, timeout: float) -> dict:
    res = {"schema": "chain/v1", "cell": "ch-2", "checks": {}, "artifacts": {}}
    d = work / "ch2"
    d.mkdir(parents=True, exist_ok=True)
    src_md = d / "src.md"
    src_md.write_text(MD, encoding="utf-8")
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p_ol, pay_ol = _ol_md(t, src_md, ol_out, timeout)
    ol_file = _ol_out_file(pay_ol, ol_out, src_md)
    ol_text = ol_file.read_text(encoding="utf-8", errors="replace") if ol_file.is_file() else ""
    final = d / "final.docx"
    p_orf, pay_orf = _orf_md(t, ol_file, "docx", final, timeout) if ol_text.strip() else (None, {})
    facts = _docx_facts(t["orf"]["py"], final, timeout) if final.is_file() else {}

    c = res["checks"]
    c["ol_cli_ok"] = p_ol.returncode == 0 and _ok(pay_ol)
    c["ol_md_nonempty"] = _chars(ol_text) > 0
    c["orf_cli_ok"] = bool(p_orf) and p_orf.returncode == 0 and (pay_orf.get("success") is not False)
    c["docx_exists"] = final.is_file() and final.stat().st_size > 0 and final.read_bytes()[:2] == b"PK"
    c["docx_openable"] = bool(facts)
    c["docx_has_tbl"] = bool(facts.get("has_tbl"))
    c["docx_tables_nonempty"] = bool(facts.get("tables"))
    res["artifacts"] = {"ol_md": str(ol_file), "final_docx": str(final)}
    return _finish(res)


def cell_ch3(t: dict, work: Path, timeout: float) -> dict:
    res = {"schema": "chain/v1", "cell": "ch-3", "checks": {}, "artifacts": {}}
    d = work / "ch3"
    d.mkdir(parents=True, exist_ok=True)
    src = d / "src.docx"
    built = _build_docx(t["opp"]["py"], src, timeout)
    opp_md = d / "opp.md"
    p_opp, pay_opp = _opp_md(t, src, opp_md, timeout) if built else (None, {})
    opp_text = opp_md.read_text(encoding="utf-8", errors="replace") if opp_md.is_file() else ""
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p_ol, pay_ol = _ol_md(t, opp_md, ol_out, timeout) if opp_text.strip() else (None, {})
    ol_file = _ol_out_file(pay_ol, ol_out, opp_md)
    ol_text = ol_file.read_text(encoding="utf-8", errors="replace") if ol_file.is_file() else ""
    final = d / "final.docx"
    p_orf, pay_orf = _orf_md(t, ol_file, "docx", final, timeout) if ol_text.strip() else (None, {})
    facts = _docx_facts(t["orf"]["py"], final, timeout) if final.is_file() else {}

    c = res["checks"]
    c["stage1_opp_ok"] = bool(p_opp) and p_opp.returncode == 0 and _ok(pay_opp)
    c["stage2_ol_ok"] = bool(p_ol) and p_ol.returncode == 0 and _ok(pay_ol)
    c["stage3_orf_ok"] = bool(p_orf) and p_orf.returncode == 0 and (pay_orf.get("success") is not False)
    c["three_products_nonempty"] = _chars(opp_text) > 0 and _chars(ol_text) > 0 and final.is_file() and final.stat().st_size > 0
    c["final_docx_has_tbl"] = bool(facts.get("has_tbl")) and _has_expected_table(facts)
    # 负向：上游（OPP）拿到坏文件必须失败，链不许继续往下走冒充成功
    bad = d / "bad.docx"
    bad.write_bytes(b"not a docx")
    bad_md = d / "bad.md"
    p_bad, pay_bad = _opp_md(t, bad, bad_md, timeout)
    c["upstream_failure_is_reported"] = p_bad.returncode != 0 and pay_bad.get("success") is not True
    c["failure_stops_chain"] = not bad_md.is_file()
    res["artifacts"] = {"opp_md": str(opp_md), "ol_md": str(ol_file), "final_docx": str(final)}
    return _finish(res)


def _item_docx_md(t: dict, d: Path, timeout: float) -> tuple[bool, dict]:
    src = d / "src.docx"
    if not _build_docx(t["opp"]["py"], src, timeout):
        return False, {"why": "fixture build failed"}
    opp_md = d / "opp.md"
    p1, pay1 = _opp_md(t, src, opp_md, timeout)
    if p1.returncode != 0 or not opp_md.is_file():
        return False, {"stage": "opp", "rc": p1.returncode}
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p2, pay2 = _ol_md(t, opp_md, ol_out, timeout)
    ol_file = _ol_out_file(pay2, ol_out, opp_md)
    if p2.returncode != 0 or not ol_file.is_file():
        return False, {"stage": "ol", "rc": p2.returncode}
    final = d / "final.docx"
    p3, pay3 = _orf_md(t, ol_file, "docx", final, timeout)
    facts = _docx_facts(t["orf"]["py"], final, timeout) if final.is_file() else {}
    ok = p3.returncode == 0 and final.is_file() and bool(facts.get("has_tbl")) and bool(facts.get("tables"))
    return ok, {"stage": "orf", "rc": p3.returncode, "has_tbl": bool(facts.get("has_tbl"))}


def _item_pptx_md(t: dict, d: Path, timeout: float) -> tuple[bool, dict]:
    src = t["opp"]["repo"] / "batch_test" / "phase0_office" / "normal.pptx"
    shutil.copy2(src, d / "normal.pptx")
    opp_md = d / "normal.md"
    p1, _ = _opp_md(t, d / "normal.pptx", opp_md, timeout)
    if p1.returncode != 0 or not opp_md.is_file():
        return False, {"stage": "opp", "rc": p1.returncode}
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p2, pay2 = _ol_md(t, opp_md, ol_out, timeout)
    ol_file = _ol_out_file(pay2, ol_out, opp_md)
    if p2.returncode != 0 or not ol_file.is_file():
        return False, {"stage": "ol", "rc": p2.returncode}
    final = d / "final.pptx"
    p3, _ = _orf_md(t, ol_file, "pptx", final, timeout)
    text, slides = "", []
    if final.is_file():
        try:
            z = zipfile.ZipFile(final)
            slides = [n for n in z.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            text = " ".join(z.read(s).decode("utf-8", "replace") for s in slides)
        except zipfile.BadZipFile:
            text = ""
    ok = p3.returncode == 0 and bool(slides) and "[zh]" in text
    return ok, {"stage": "orf", "rc": p3.returncode, "slides": len(slides) if final.is_file() else 0}


def _item_html_md(t: dict, d: Path, timeout: float) -> tuple[bool, dict]:
    src = t["opp"]["repo"] / "batch_test" / "phase6_web" / "normal.html"
    shutil.copy2(src, d / "normal.html")
    opp_md = d / "html.md"
    p1, _ = _opp_md(t, d / "normal.html", opp_md, timeout)
    if p1.returncode != 0 or not opp_md.is_file():
        return False, {"stage": "opp", "rc": p1.returncode}
    ol_out = d / "ol"
    ol_out.mkdir(exist_ok=True)
    p2, pay2 = _ol_md(t, opp_md, ol_out, timeout)
    ol_file = _ol_out_file(pay2, ol_out, opp_md)
    if p2.returncode != 0 or not ol_file.is_file():
        return False, {"stage": "ol", "rc": p2.returncode}
    final = d / "final.html"
    p3, _ = _orf_md(t, ol_file, "html", final, timeout)
    text = final.read_text(encoding="utf-8", errors="replace") if final.is_file() else ""
    ok = p3.returncode == 0 and "<html" in text.lower() and "[zh]" in text
    return ok, {"stage": "orf", "rc": p3.returncode, "html_chars": len(text)}


def _item_docx_xliff(t: dict, d: Path, timeout: float) -> tuple[bool, dict]:
    src = d / "src.docx"
    if not _build_docx(t["opp"]["py"], src, timeout):
        return False, {"why": "fixture build failed"}
    xlf_out = d / "xlf"
    xlf_out.mkdir(exist_ok=True)
    p1, pay1 = _opp_xlf(t, src, xlf_out, timeout)
    xlf = xlf_out / "src.xlf"
    skel = xlf_out / "src.skeleton.zip"
    if p1.returncode != 0 or not xlf.is_file() or not skel.is_file():
        return False, {"stage": "opp-xlf", "rc": p1.returncode}
    ol_out = d / "olx"
    ol_out.mkdir(exist_ok=True)
    p2, pay2 = _ol_xliff(t, xlf, ol_out, timeout)
    ol_xlf = _ol_out_file(pay2, ol_out, xlf)
    if p2.returncode != 0 or not ol_xlf.is_file():
        return False, {"stage": "ol-xliff", "rc": p2.returncode}
    final = d / "final.docx"
    p3, _ = _orf_xliff(t, skel, ol_xlf, final, "docx", timeout)
    xml = ""
    if final.is_file():
        try:
            xml = zipfile.ZipFile(final).read("word/document.xml").decode("utf-8", "replace")
        except (zipfile.BadZipFile, KeyError):
            xml = ""
    cells_ok = all(c in xml for c in CELLS)
    ok = p3.returncode == 0 and "<w:tbl" in xml and cells_ok
    return ok, {"stage": "orf-xliff", "rc": p3.returncode, "cells_ok": cells_ok, "has_tbl": "<w:tbl" in xml}


def cell_ch4(t: dict, work: Path, timeout: float) -> dict:
    res = {"schema": "chain/v1", "cell": "ch-4", "checks": {}, "artifacts": {}}
    d = work / "ch4"
    d.mkdir(parents=True, exist_ok=True)
    items = {
        "docx_md": _item_docx_md,
        "pptx_md": _item_pptx_md,
        "html_md": _item_html_md,
        "docx_xliff": _item_docx_xliff,
    }
    items_ok = {}
    for name, fn in items.items():
        sub = d / name
        sub.mkdir(parents=True, exist_ok=True)
        try:
            ok, info = fn(t, sub, timeout)
        except subprocess.TimeoutExpired:
            ok, info = False, {"why": "timeout"}
        items_ok[name] = bool(ok)
        res["artifacts"][name] = {"ok": bool(ok), **info}

    # 单格失败不拉死后续：先塞一个坏文件（必失败），再跑格式批 —— 后面的必须照样过
    iso_dir = d / "isolation"
    iso_dir.mkdir(parents=True, exist_ok=True)
    bad_failed = False
    try:
        bad = iso_dir / "bad.docx"
        bad.write_bytes(b"not a docx")
        bad_md = iso_dir / "bad.md"
        p_bad, pay_bad = _opp_md(t, bad, bad_md, timeout)
        bad_failed = (
            p_bad.returncode != 0
            and pay_bad.get("success") is not True
            and not bad_md.is_file()
        )
    except subprocess.TimeoutExpired:
        bad_failed = False
    after_ok, after_info = False, {}
    try:
        after_ok, after_info = _item_docx_md(t, iso_dir, timeout)
    except subprocess.TimeoutExpired:
        after_ok, after_info = False, {"why": "timeout"}

    c = res["checks"]
    c["docx_md_chain"] = items_ok["docx_md"]
    c["pptx_md_chain"] = items_ok["pptx_md"]
    c["html_md_chain"] = items_ok["html_md"]
    c["docx_xliff_cells_preserved"] = items_ok["docx_xliff"]
    c["single_failure_contained"] = bool(bad_failed) and bool(after_ok)
    res["isolation"] = {"bad_item_failed": bool(bad_failed), "next_item_still_ok": bool(after_ok), **after_info}
    return _finish(res)


HANDLERS = {"ch-1": cell_ch1, "ch-2": cell_ch2, "ch-3": cell_ch3, "ch-4": cell_ch4}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cell", required=True, choices=sorted(HANDLERS))
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix=f"chain-{args.cell}-"))
    out_dir.mkdir(parents=True, exist_ok=True)

    tools, env_err = _tools()
    if tools is None:
        res = {
            "schema": "chain/v1", "cell": args.cell, "checks": {}, "red": [],
            "env": env_err, "ok": False, "code": 127,
        }
    else:
        try:
            res = HANDLERS[args.cell](tools, out_dir, args.timeout)
        except subprocess.TimeoutExpired:
            res = {"schema": "chain/v1", "cell": args.cell, "checks": {}, "red": ["timeout"], "ok": False, "code": 1}

    (out_dir / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for k, v in res.get("checks", {}).items():
            print(f"{'PASS' if v else 'FAIL'}  {k}")
        for line in res.get("red", []):
            print(f"  red: {line}")
    return int(res.get("code", 1))


if __name__ == "__main__":
    sys.exit(main())
