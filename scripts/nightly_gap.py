#!/usr/bin/env python3
"""nightly_gap.py — 不眠计划 · Omni Suite 差距计算器（L2-a）

把「当前产出 vs 完成定义（DoD）」算成机器可读矩阵。
**冻结区**：coding agent 只跑、不改。

DoD：**201 个格子 × 2 条通道（CLI / MCP）= 402 次格子运行**全部通过。
- 201 = md 路径 11 输入 × 15 输出（165）+ xliff 路径 6 × 6（36）
- 两条通道各 201 格：CLI 走 scripts/format_matrix_verifier.py，
  MCP 走 scripts/mcp_matrix_verifier.py（同 201 格，改走 MCP 工具调用）

⚠️ 三条抗作弊规矩（都来自实测，不是推测）：

1. **跳过 ≠ 通过**。验证器对缺外部二进制的格子（pandoc / md2pptx / aspose）
   自动 skip，且 "exits 0 if all non-skipped cells pass" —— 也就是说
   **什么都不装、全靠 skip，也能拿 exit 0**。故 skip 单独计数，并拆成三类：
   **需清理的 skip**（环境/能力类，装上二进制或补能力才算真进展）进 `gap_units`
   —— 它是 DoD 的差距本体；**豁免的 skip**（因夹具内容缺失而必然跳过，
   `EXEMPT_SKIP_REASONS`）是夹具内容依赖、非能力缺陷，**不计入 `gap_units`**，
   要清掉它们需要补语料；**签字移出的结构性拒绝**（`signed_debt`，owner
   2026-11-19 裁定不投，#374）同样不计入 `gap_units`，但格清单仍全量呈现。
   豁免项与结构性格子**仍原样出现在通道 skipped 总数里**，不静默吞掉。
   另设**回归护栏** `regression_gap`（逐格比对 + 每通道 skip 不得超过 `--max-skip`），
   专门抓「跳过数变多」与「两通道对同一格判定分叉」两类退步——
   2026-10-30 实测 CLI skip 65 / MCP skip 55，总数恰差 10（CLI 多 skip 的
   MD→CSV 守卫 MCP 没有，issue #234），只比总数的旧护栏完全看不见。
2. **解释器必须先探活**。验证器按 `suite_root/.venv_ol/bin/python` 选解释器，
   选到缺 `opp`/`orf`/`ol_cli` 的环境时**不会报环境错**，而是让 201 格逐个 FAIL ——
   实测拿到过 128 fail / 0 pass 的**全假红**矩阵。故先探活，不通即 exit 2。
3. **拿不到数据 ≠ 通过**。第一版脚本在这里犯过错：验证器没落 `matrix.json` 时
   `total/passed/failed/skipped` 全是 0，两个口径都算出 0
   （`gap_units = 0 + 0`、`regression_gap = 0 + 0`）
   于是**报了「390 格全过」的假绿**。现在：任一通道拿不到矩阵、或总数不等于
   预期 402，一律 **exit 2**，绝不判绿。

   （配套：CLI 验证器**只有传 `--json` 才写 `matrix.json`**，不传只写 `matrix.md`；
   MCP 验证器无条件写 json 但不认 `--parallel`。两者的开关差异按能力探测。）

用法：python3 scripts/nightly_gap.py [--out-dir DIR] [--subset S] [--corpus minimal|real]
                                      [--fidelity] [--max-skip N] [--parallel N] [--skip-run]
两个口径，**别混用**（混用会重演「跳过就等于达标」的假绿）：

1. **DoD 口径（判定与退出码只用它）**
   `gap_units = fail 合计 + Σ_通道 (skipped_通道 − exempt_通道 − signed_debt_通道)`
   ——「还需清理的跳过格子数」：夹具内容依赖的豁免项不算差距，
   2026-11-19 owner 签字移出的结构性拒绝（58 格跨格式 XLIFF）也不计入。
   `gap_units == 0` → exit 0；否则 exit 1。
2. **回归护栏（只抓退步，不参与判定）**
   `regression_gap = fail 合计 + CLI/MCP 逐格分叉数 + Σ_通道 max(0, skipped_通道 − --max-skip)`
   —— **逐格分叉**：同一格 `(inp, outp, path)` 在两通道 status 不一致
   （或缺侧）即计 1（issue #234）；**每通道**基线（默认 52/通道）各自比、不相加。
   护栏 0 **≠ 达标**：把 `--max-skip` 调宽只会洗掉退步告警，
   洗不掉 DoD 差距（exit 仍由 `gap_units` 定）。

退出码：0 = gap_units 归零 / 1 = 仍有差距（fail 或需清理的 skip > 0）/ 2 = 环境、用法或取数错误
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REQUIRED_MODULES = ("opp.cli", "orf", "ol_pool")
EXPECTED_TOTAL = 402          # 201 格 × 2 通道
DEFAULT_MAX_SKIP = 52         # 回归护栏基线（**每通道**口径，2026-10-01 裁定，2026-11-21
                              # owner 授权收紧 67→52 —— #383 遗留项：EVA-01 全依赖环境
                              # 2026-11-20 终跑实测 52/通道，余量 0，任何新增 skip 即超额）
EXEMPT_SKIP_REASONS = (
    # 因**夹具内容缺失**而必然跳过的理由子串（豁免 = 夹具内容依赖，非能力缺陷；
    # 要清掉它们需要补语料，见 docs/NIGHTLY.md）。
    # ⚠️ 只收**补语料就能清掉**的：pandoc / nbformat / xliff 之类环境或能力类跳过
    # **不在此列**，仍属「需清理的 skip」。
    #
    # 2026-11-25 owner 裁定（B20）：只有「中间 MD 缺 JSON 代码块」这一类值得补语料
    # （给 docx/pptx/xlsx/xml 四类夹具各补一段 JSON 块即可转绿）。其余内容依赖类
    # （SRT 需要时间码、CSV 需要表格、PPTX/XLSX 需要表格内容）在**只喂样例 MD** 的
    # 前提下补不出来 —— 它们不是「语料欠债」，是「这条通道按设计不产出」，转签字单列
    # （见 SIGNED_UNREACHABLE_PATTERNS）。
    "MD→JSON requires JSON code block",
)

#: owner 2026-11-25 签字移出（B20）：内容依赖但**补语料也补不出来**的跳过。
#: 与 STRUCTURAL_REFUSAL_PATTERNS（XLIFF 跨格式，按设计拒绝）并列计入 signed_debt，
#: 同样**保留**格清单 / reason / citation，审计仍看得见。
SIGNED_UNREACHABLE_PATTERNS = (
    "MD→SRT requires timestamped cues",
    "MD→CSV requires a table",
    "XLSX→PPTX: no slide content",
    "PPTX→XLSX: no table content",
)
SIGNED_UNREACHABLE_CITATION = "ACCEPTED_GAPS.md「Why 34 content-dependent skips are signed off, not backlog」"
SIGNED_UNREACHABLE_CORRECT_PATH = (
    "该通道需要带时间码/表格的专用语料，样例 MD 不产出；真要清就先造语料再重签"
)


def is_signed_unreachable(reason: str) -> bool:
    """跳过理由是否属于「内容依赖但样例语料补不出来」的已签字项（B20）。"""
    return any(pat in reason for pat in SIGNED_UNREACHABLE_PATTERNS)


def is_exempt(reason: str) -> bool:
    """跳过理由是否属于「夹具内容缺失」类 → 计入 exempt_skips，与「需清理的 skip」分开看。"""
    return any(pat in reason for pat in EXEMPT_SKIP_REASONS)


# ---------------------------------------------------------------------------
# 结构性拒绝（suite#293）——2026-11-19 owner 签字（e2e#374）后移出 gap 计数。
#
# 「结构性拒绝」= 按设计不可能做的格子：每一个 `xliff2*` converter 都是
# same-container re-injector —— 读骨架、改文本节点、原容器重打包，骨架即
# 目标格式，真跨格式需要"中性模型/渲染"阶段。依据：ACCEPTED_GAPS.md
# 「Why the cross-format bucket is structural」节（2026-10-10 nightly 的
# 58 格 = 29×2 通道全在此桶）。
#
# ⚠️ 2026-11-19 owner 裁定「不投」：这些格子**不再计入 needs_cleanup /
# gap_units**（`signed_debt`，见 main()）。但格清单、reason、citation、
# correct_path 全部保留呈现，审计仍看得见；任何**新增**格都必须重新签字
# 才免，不能靠本常量组自动继承豁免。
STRUCTURAL_REFUSAL_PATTERNS = (
    "XLIFF cross-format not supported by ORF converters",
)
STRUCTURAL_REFUSAL_CITATION = "ACCEPTED_GAPS.md「Why the cross-format bucket is structural」"
STRUCTURAL_REFUSAL_CORRECT_PATH = "orf apply-md --target-format <fmt>（MD 通道 16 输出即中性模型/渲染阶段）"
SIGNED_DEBT_MODE = "structural_refusal_signed_off_2026-11-19"
SIGNED_DEBT_SIGNED_OFF = "owner 2026-11-19 (#374)"


def is_structural_refusal(reason: str) -> bool:
    """跳过理由是否属于「按设计不可能做」的结构性拒绝（owner 已签字移出 gap）。"""
    return any(pat in reason for pat in STRUCTURAL_REFUSAL_PATTERNS)


def collect_structural_refusals(cells: list) -> list[dict]:
    """从 matrix.json cells 里收集结构性拒绝格子，逐格附原因与正确路径。

    每项：{"inp", "outp", "path", "reason", "citation", "correct_path"}。
    """
    out: list[dict] = []
    for c in cells:
        if c.get("status") != "skip":
            continue
        reason = (c.get("skip_reason") or c.get("detail") or "").strip()
        if is_structural_refusal(reason):
            out.append({
                "inp": c.get("inp"),
                "outp": c.get("outp"),
                "path": c.get("path"),
                "reason": reason[:60],
                "citation": STRUCTURAL_REFUSAL_CITATION,
                "correct_path": STRUCTURAL_REFUSAL_CORRECT_PATH,
            })
        elif is_signed_unreachable(reason):
            # owner 2026-11-25（B20）签字移出：内容依赖但样例语料补不出来
            out.append({
                "inp": c.get("inp"),
                "outp": c.get("outp"),
                "path": c.get("path"),
                "reason": reason[:60],
                "citation": SIGNED_UNREACHABLE_CITATION,
                "correct_path": SIGNED_UNREACHABLE_CORRECT_PATH,
            })
    return out


_NIGHTLY_BASE = REPO / "test_artifacts" / "nightly" / "base.json"

# 账本新鲜度窗口（小时）：超过它说明跨仓编排的 base.json 已过期，
# bench 行不再引用账本里的旧 SHA，回退到现读各仓 git HEAD。
BENCH_MAX_AGE_HOURS = 12.0


def _load_default_repos() -> list[str]:
    """本仓 + 三个子库 —— 套件自己的 base 口径。

    跨仓编排的 6 仓基点由 workspace 级 `99-Tools/nightly/nightly_sync.py` 负责，
    不在这里（2026-10-24 边界整改：本仓不再引用别的产品线）。
    """
    return [
        str(REPO),
        str(REPO / "Omni_Pre_Processor"),
        str(REPO / "Omni_Localizer"),
        str(REPO / "Omni_Re_Formatter"),
    ]


DEFAULT_REPOS = _load_default_repos()


def _git_identity(path: str) -> tuple[str, str]:
    """现读一个仓的 (branch, sha)；任一取不到都写 "<unknown>"。"""
    def _run(*args: str) -> str:
        try:
            r = subprocess.run(["git", "-C", path, *args],  # noqa: S603
                               capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""

    branch = _run("rev-parse", "--abbrev-ref", "HEAD") or "<unknown>"
    sha = _run("rev-parse", "HEAD") or "<unknown>"
    return branch, sha


def _fmt_bench_entry(name: str, branch: str | None, sha: str | None) -> str:
    return f"{name}={branch or '<unknown>'}@{sha or '<unknown>'}"


def _ledger_is_stale(data: dict, now: datetime, max_age_hours: float) -> bool:
    """账本是否早于新鲜度窗口。

    没有 `generated_at` 字段 → 视为新鲜（向后兼容旧夹具）；
    字段存在但解析失败 / 时区不可比 → 也按新鲜处理，不由过期判定推翻账本。
    """
    raw = data.get("generated_at")
    if not raw:
        return False
    try:
        generated_at = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return False
    try:
        age = now - generated_at
    except TypeError:
        return False
    return age > timedelta(hours=max_age_hours)


def bench_line(base_path: Path | None = None, *,
               max_age_hours: float = BENCH_MAX_AGE_HOURS,
               now: datetime | None = None) -> str:
    """构造 gap.md 头部的 bench 行：报告正文自答「这份矩阵测的是哪棵树」。

    优先读本轮同步账本 `test_artifacts/nightly/base.json`（其 `after` 是同步后
    即将被测的 SHA）；账本缺失、解析失败或 `generated_at` 超过
    `max_age_hours` 时现读各仓 git HEAD；都取不到写 `<unknown>`。
    现读 git 时若账本里有 `path`，沿用账本那份仓清单（它是六仓的唯一权威清单）。
    """
    path = base_path if base_path is not None else _NIGHTLY_BASE
    data: dict = {}
    records: list = []
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records = data.get("repos") or []
        except (OSError, ValueError):
            data = {}
            records = []
    if now is None:
        now = datetime.now().astimezone()
    entries: list[str] = []
    if records and not _ledger_is_stale(data, now, max_age_hours):
        for r in records:
            entries.append(_fmt_bench_entry(
                str(r.get("name") or "<unknown>"),
                r.get("branch"),
                r.get("after") or r.get("before"),
            ))
    else:
        live = [(str(r.get("name") or "<unknown>"), r.get("path"))
                for r in records if r.get("path")]
        if live:
            for name, repo_path in live:
                branch, sha = _git_identity(str(repo_path))
                entries.append(_fmt_bench_entry(name, branch, sha))
        else:
            for repo_path in DEFAULT_REPOS:
                name = Path(str(repo_path).rstrip("/")).name or str(repo_path)
                branch, sha = _git_identity(str(repo_path))
                entries.append(_fmt_bench_entry(name, branch, sha))
    if not entries:
        entries = ["<unknown>"]
    return "- bench：" + " · ".join(entries)


def tally_cells(cells: list) -> tuple[dict, dict, dict]:
    """统计一个通道的 matrix.json cells → (skip 理由计数, fail 格子, 豁免理由计数)。

    豁免判定用**完整**理由文本（不截断），避免 60 字符截断吞掉子串。
    """
    skips: dict[str, int] = {}
    fails: dict[str, int] = {}
    exempt: dict[str, int] = {}
    for c in cells:
        if c.get("status") == "skip":
            reason = (c.get("skip_reason") or c.get("detail") or "unknown").strip()
            key = reason[:60]
            skips[key] = skips.get(key, 0) + 1
            if is_exempt(reason):
                exempt[key] = exempt.get(key, 0) + 1
        elif c.get("status") == "fail":
            key = f"{c.get('inp')}→{c.get('outp')} ({c.get('path')})"
            fails[key] = fails.get(key, 0) + 1
    return skips, fails, exempt


def find_divergent_cells(cells_a: list, cells_b: list,
                         name_a: str = "CLI", name_b: str = "MCP") -> list[dict]:
    """逐格比对两条通道（issue #234）：同一格 ``(inp, outp, path)`` 状态不一致 → 分叉。

    只比 status（pass/skip/fail），不比产物字节。某一侧缺格也算分叉
    （status 记为 "missing"）——通道丢格是比状态分叉更糟的静默退步。
    返回列表每项：{"cell": {inp, outp, path}, name_a: {status, reason},
    name_b: {status, reason}}（理由取 skip_reason 或 detail，可为空串）。
    """
    def _key(c: dict) -> tuple:
        return (c.get("inp"), c.get("outp"), c.get("path"))

    def _side(cells: list) -> dict:
        return {_key(c): c for c in cells if c.get("inp") is not None}

    def _record(c: dict | None, status: str) -> dict:
        if c is None:
            return {"status": "missing", "reason": ""}
        return {"status": status,
                "reason": (c.get("skip_reason") or c.get("detail") or "").strip()}

    map_a, map_b = _side(cells_a), _side(cells_b)
    out: list[dict] = []
    for k in sorted(set(map_a) | set(map_b),
                    key=lambda t: (str(t[2]), str(t[0]), str(t[1]))):
        a, b = map_a.get(k), map_b.get(k)
        sa = (a or {}).get("status", "missing")
        sb = (b or {}).get("status", "missing")
        if sa == sb:
            continue
        out.append({
            "cell": {"inp": k[0], "outp": k[1], "path": k[2]},
            name_a: _record(a, sa),
            name_b: _record(b, sb),
        })
    return out


def supported_flags(script: str) -> dict:
    """验证器支持哪些透传参数（**能力探测**，不硬编码——MCP 验证器暂不认 --fidelity）。"""
    src = (REPO / "scripts" / script).read_text(encoding="utf-8")
    return {f: f"--{f}" in src for f in ("subset", "corpus", "fidelity")}


def preflight(python: str) -> list[str]:
    """返回缺失模块列表；空 = 环境可用。这是防「全假红」的第一道闸。"""
    missing = []
    for mod in REQUIRED_MODULES:
        r = subprocess.run([python, "-c", f"import {mod}"],  # noqa: S603
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            missing.append(mod)
    return missing


def run_verifier(python: str, script: str, out_dir: Path, timeout: int,
                 parallel: int = 1, run_opts: dict | None = None) -> dict:
    """跑一个通道的验证器，读它自己落的 matrix.json。

    开关按**能力探测**传，不硬编码：
    - `--parallel`：MCP 验证器不认，硬传会直接报错退出
    - `--json`：CLI 验证器只有传它才写 matrix.json（不传只写 matrix.md）
    - `--subset` / `--corpus` / `--fidelity`：口径透传，同样按验证器是否认该参数决定
    - `--real-pandoc`：验证器认就传，关掉 fake pandoc seam（e2e#558：
      CLI 通道默认 fake pandoc，MCP 通道是真 pandoc，口径必须一致）
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = REPO / "scripts" / script
    src = script_path.read_text(encoding="utf-8")
    opts = run_opts or {}
    cmd = [python, str(script_path), "--out-dir", str(out_dir)]
    if parallel > 1 and "--parallel" in src:
        cmd += ["--parallel", str(parallel)]
    if "--json" in src:
        cmd += ["--json"]
    applied: dict = {}
    if opts.get("subset") and "--subset" in src:
        cmd += ["--subset", opts["subset"]]
        applied["subset"] = opts["subset"]
    if opts.get("corpus") and "--corpus" in src:
        cmd += ["--corpus", opts["corpus"]]
        applied["corpus"] = opts["corpus"]
    if opts.get("fidelity") and "--fidelity" in src:
        cmd += ["--fidelity"]
        applied["fidelity"] = True
    # e2e#558: CLI 通道默认会导出 OMNI_TEST_FAKE_PANDOC=1（fake 模板无正文），
    # MCP 通道强制 scrub 该变量。两条通道口径必须一致 → CLI 也传 --real-pandoc。
    # 按能力探测：MCP 验证器不认这个参数，不硬传。
    if "--real-pandoc" in src:
        cmd += ["--real-pandoc"]
        applied["real_pandoc"] = True

    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True,  # noqa: S603
                       cwd=REPO, timeout=timeout)
    payload: dict = {"script": script, "returncode": r.returncode,
                     "duration_s": round(time.time() - t0, 1),
                     "options_applied": applied,
                     "options_supported": supported_flags(script)}

    data_path = out_dir / "matrix.json"
    if data_path.is_file():
        d = json.loads(data_path.read_text(encoding="utf-8"))
        payload.update({k: d.get(k) for k in
                        ("total", "passed", "skipped", "failed", "duration_s")})
        skips, fails, exempt = tally_cells(d.get("cells") or [])
        payload["skip_reasons"] = skips
        payload["failed_cells"] = fails
        payload["exempt_skip_reasons"] = exempt
        payload["_cells"] = d.get("cells") or []  # main() 里逐格比对用，写盘前剔除
    else:
        payload["error"] = (f"没有产出 matrix.json；rc={r.returncode}；"
                            f"stderr={r.stderr.strip()[-400:]}")
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nightly_gap.py")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--out-dir", default="/tmp/omni-nightly")
    ap.add_argument("--max-skip", type=int, default=DEFAULT_MAX_SKIP,
                    help=f"**回归护栏**的每通道跳过基线（默认 {DEFAULT_MAX_SKIP}）："
                         "每通道 max(0, skipped − 本值) 计入 regression_gap，"
                         "两通道各自比、不相加。**它不决定判定与退出码**"
                         "（判定只看 gap_units）；调宽它不会让差距消失")
    ap.add_argument("--expect-total", type=int, default=EXPECTED_TOTAL,
                    help="预期格子总数（矩阵形状变了就要人来确认，不是自动放行）")
    ap.add_argument("--subset", default="",
                    help="透传给两个验证器：只跑指定输入子集（逗号分隔，如 docx,md）；"
                         "空 = 全量（子集跑要同时调 --expect-total）")
    ap.add_argument("--corpus", choices=["minimal", "real"], default="minimal",
                    help="透传给两个验证器：矩阵夹具口径（默认 minimal = 最小夹具，"
                         "real = test_corpus/ 真实夹具）")
    ap.add_argument("--fidelity", action="store_true",
                    help="透传给两个验证器：通过的格子再算内容保真度分数"
                         "（验证器不认该参数时按能力探测跳过，不报错）")
    ap.add_argument("--skip-run", action="store_true",
                    help="只算差异，不重跑验证器（读已有 matrix.json）")
    ap.add_argument("--timeout", type=int, default=7200)
    ap.add_argument("--parallel", type=int, default=1,
                    help="验证器内部并发（默认 1=顺序，判据更稳；夜间可加大提速）")
    ap.add_argument("--json-out", default="")
    ap.add_argument("--md-out", default="")
    args = ap.parse_args(argv)

    python = shutil.which(args.python) or args.python
    missing = preflight(python)
    if missing:
        print(f"解释器不可用：{python}\n"
              f"  缺模块：{', '.join(missing)}\n"
              f"  这条不是差距，是环境问题。验证器在这种环境下会把 201 格逐个\n"
              f"  判成 FAIL（实测 128 fail / 0 pass 的全假红），所以这里直接拦下。\n"
              f"  修法见 SETUP.md：用装了 OPP/OL/ORF 三件套的 .venv_ol 解释器。",
              file=sys.stderr)
        return 2

    out_root = Path(args.out_dir)
    run_opts = {"subset": args.subset, "corpus": args.corpus, "fidelity": args.fidelity}
    channels: dict[str, dict] = {}
    for name, script in (("CLI", "format_matrix_verifier.py"),
                         ("MCP", "mcp_matrix_verifier.py")):
        d = out_root / name.lower()
        if args.skip_run:
            data_path = d / "matrix.json"
            if not data_path.is_file():
                channels[name] = {"script": script, "error": f"缺 {data_path}"}
                continue
            raw = json.loads(data_path.read_text(encoding="utf-8"))
            payload: dict = {"script": script, "returncode": None, "cached": True,
                             "options_supported": supported_flags(script)}
            payload.update({k: raw.get(k) for k in
                            ("total", "passed", "skipped", "failed", "duration_s")})
            skips, fails, exempt = tally_cells(raw.get("cells") or [])
            payload["skip_reasons"] = skips
            payload["failed_cells"] = fails
            payload["exempt_skip_reasons"] = exempt
            payload["_cells"] = raw.get("cells") or []  # main() 里逐格比对用，写盘前剔除
            channels[name] = payload
        else:
            channels[name] = run_verifier(python, script, d, args.timeout,
                                          args.parallel, run_opts)

    # —— 抗作弊 3：拿不到数据不许判绿 ——
    no_data = [n for n, c in channels.items() if not (c.get("total") or 0)]
    if no_data:
        lines = [f"取数失败：{', '.join(no_data)} 通道没有可用矩阵。",
                 "  「拿不到数据」不等于「通过」——按环境/取数错误处理，不判绿。"]
        for n in no_data:
            if channels[n].get("error"):
                lines.append(f"  {n}: {channels[n]['error']}")
        print("\n".join(lines), file=sys.stderr)
        return 2

    total = sum(c.get("total") or 0 for c in channels.values())
    passed = sum(c.get("passed") or 0 for c in channels.values())
    failed = sum(c.get("failed") or 0 for c in channels.values())
    skipped = sum(c.get("skipped") or 0 for c in channels.values())

    if total != args.expect_total:
        hint = ("\n  注意：--subset 子集跑的总格数会变小，需人同时给 --expect-total。"
                if args.subset else "")
        print(f"矩阵形状变了：实测 {total} 格，预期 {args.expect_total} 格。\n"
              f"  这可能是**真变化**（矩阵扩展/收缩），也可能是取数出了问题。\n"
              f"  不自动放行，需人确认后调整 --expect-total。{hint}", file=sys.stderr)
        return 2

    # —— 回归护栏第 3 项：CLI/MCP 逐格比对（issue #234）——
    # skip 总数相同也可能藏分叉（实测：CLI skip 65 / MCP skip 55，总数恰差 10，
    # 旧护栏只比总数就看不见）。同一格两通道状态不一致（或缺侧）计入 regression_gap。
    _cells_by_ch = {n: (channels[n].pop("_cells", None) or []) for n in channels}
    _ch_names = sorted(_cells_by_ch)
    divergent_cells: list[dict] = []
    for i in range(len(_ch_names)):
        for j in range(i + 1, len(_ch_names)):
            divergent_cells += find_divergent_cells(
                _cells_by_ch[_ch_names[i]], _cells_by_ch[_ch_names[j]],
                _ch_names[i], _ch_names[j])
    divergence = len(divergent_cells)

    # —— 结构性拒绝（suite#293）：分类只用于「呈现 + 签字移出」。判定算式里
    #    仅把 owner 2026-11-19 签字的 structural 格数作为 signed_debt 扣掉。 ——
    structural_by_ch = {n: collect_structural_refusals(cells)
                        for n, cells in _cells_by_ch.items()}
    structural_total = sum(len(v) for v in structural_by_ch.values())

    # —— 两个口径，物理分开 ——
    # 1) DoD 口径（判定与退出码用它）：gap = fail 合计 +
    #    Σ_通道 (skipped − exempt − signed_debt)
    #    即「还需清理的跳过格子数」——夹具内容依赖的豁免项、owner 签字移出的
    #    结构性拒绝（2026-11-19，#374）都不算能力差距。
    # 2) 回归护栏（只抓退步）：gap = fail 合计 + Σ_通道 max(0, skipped − max_skip)
    #    （老口径把两条通道的 skip 相加后比一次，134 恒超 67，永远收敛不到 0。）
    #
    # ⚠️ 两者不能互相顶替：护栏判 0 只说明「跳过没变多」，不说明「没有差距」。
    #    反过来，DoD 口径也不该被护栏替代——否则 44 个需清理的 skip 会被
    #    `--max-skip 200` 洗成 exit 0，又回到「跳过就等于达标」的老毛病。
    needs_cleanup: dict[str, int] = {}
    excess: dict[str, int] = {}
    exempt_reasons: dict[str, dict] = {}
    exempt_skips: dict[str, int] = {}
    signed_debt: dict[str, int] = {}
    per_channel: dict[str, dict] = {}
    for name, c in channels.items():
        ch_failed = c.get("failed") or 0
        ch_skipped = c.get("skipped") or 0
        exempt_reasons[name] = c.get("exempt_skip_reasons") or {}
        ch_exempt = sum(exempt_reasons[name].values())
        exempt_skips[name] = ch_exempt
        ch_signed = len(structural_by_ch.get(name, []))
        signed_debt[name] = ch_signed
        ch_needs = max(0, ch_skipped - ch_exempt - ch_signed)
        needs_cleanup[name] = ch_needs
        excess[name] = max(0, ch_skipped - args.max_skip)
        per_channel[name] = {
            "total": c.get("total") or 0,
            "passed": c.get("passed") or 0,
            "skipped": ch_skipped,
            "failed": ch_failed,
            "exempt": ch_exempt,
            "signed_debt": ch_signed,
            "needs_cleanup": ch_needs,
            "regression_excess": excess[name],
        }
    needs_cleanup_total = sum(needs_cleanup.values())
    excess_total = sum(excess.values())
    signed_debt_total = sum(signed_debt.values())
    gap_units = failed + needs_cleanup_total            # DoD 口径：判定与退出码
    # 回归护栏：只抓退步 —— fail 合计 + 逐格分叉（issue #234）+ 每通道 skip 超基线
    regression_gap = failed + divergence + excess_total

    result = {
        "schema": "nightly-gap/2",
        "project": "Omni Suite",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "interpreter": python,
        "total_units": total,
        "passing_units": passed,
        "failed": failed,
        "skipped": skipped,
        "max_skip": args.max_skip,
        "baseline_mode": "per_channel",
        # —— 判定口径：DoD（还需清理的跳过 + fail）。exit 由它决定 ——
        "gap_units": gap_units,
        "gap_mode": "needs_cleanup_plus_failed",
        # —— 回归护栏：逐格分叉（issue #234）+ 跳过数有没有变多（每通道比 --max-skip）。
        #    **不参与判定**（exit 只由 gap_units 决定）——
        "regression_gap": regression_gap,
        "regression_mode": "per_cell_divergence_plus_max_skip",
        "channel_divergence": divergence,
        "divergent_cells": divergent_cells,
        "needs_cleanup_total": needs_cleanup_total,
        # —— 2026-11-19 owner 签字（#374）：结构性拒绝移出 gap 计数。
        #    仍保留完整格清单，审计可见；新增格必须重新签字才免。 ——
        "signed_debt_units": signed_debt_total,
        "signed_debt_mode": SIGNED_DEBT_MODE,
        "per_channel": per_channel,
        "exempt_skips": exempt_skips,
        "exempt_skip_reasons": exempt_reasons,
        # —— 结构性拒绝（suite#293）：呈现桶 + 2026-11-19 签字移出。
        #    格清单/reason/citation/correct_path 原样保留；判定只扣 signed_debt。 ——
        "structural_refusals": {
            "total": structural_total,
            "still_counted_in_gap_units": False,
            "signed_off": SIGNED_DEBT_SIGNED_OFF,
            "citation": STRUCTURAL_REFUSAL_CITATION,
            "correct_path": STRUCTURAL_REFUSAL_CORRECT_PATH,
            "per_channel": {n: {"count": len(v), "cells": v}
                            for n, v in structural_by_ch.items()},
        },
        "run_options": {"subset": args.subset, "corpus": args.corpus,
                        "fidelity": args.fidelity},
        "channels": channels,
    }

    # —— 护栏与判定是两个数，判定行必须同时给出，避免「护栏 0 = 达标」的误读 ——
    if regression_gap > 0:
        parts = []
        if divergence:
            parts.append(f"CLI/MCP 逐格比对 {divergence} 格状态分叉")
        if excess_total:
            parts.append(f"skip 超基线 {args.max_skip}/通道 {excess_total} 格")
        if failed:
            parts.append(f"fail {failed} 格")
        guard = f"回归护栏 {regression_gap} > 0（{'；'.join(parts)}）= 退步"
    else:
        guard = (f"回归护栏 {regression_gap} ≤ 基线 {args.max_skip}/通道"
                 f"且无逐格分叉")
    split = " · ".join(f"{n} {needs_cleanup[n]} = 总 skip "
                       f"{per_channel[n]['skipped']} − 豁免 "
                       f"{per_channel[n]['exempt']} − 签字移出 "
                       f"{per_channel[n]['signed_debt']}" for n in channels)
    if gap_units > 0:
        verdict = (f"- 判定：**仍有差距（fail {failed} + 需清理 skip "
                   f"{needs_cleanup_total}）**（{split}；{guard} → "
                   f"gap_units {gap_units}，exit 1）")
    elif skipped:
        verdict = (f"- 判定：**达标（fail {failed} + 需清理 skip "
                   f"{needs_cleanup_total}）**（{split}；{guard} → "
                   f"gap_units {gap_units}，exit 0；剩下的 skip 全是豁免项或"
                   f"已签字移出的结构性拒绝，不算能力差距，但豁免项要清掉"
                   f"需要补语料）")
    else:
        verdict = (f"- 判定：**两通道 {total} 格全过，无 fail、无需清理的 skip**"
                   f"（{guard} → gap_units {gap_units}，exit 0）")
    md = ["# Omni Suite 差距矩阵", "", bench_line(), verdict, "",
          "- 判定口径（DoD，决定 exit）：`gap_units` = fail 合计 + "
          f"Σ_通道 (skipped − exempt − signed_debt) = {failed} + "
          f"{needs_cleanup_total} = "
          f"**{gap_units}**（= 还需清理的跳过格子数，**豁免项与 2026-11-19 "
          f"签字移出的结构性拒绝 {signed_debt_total} 格不算差距**）",
          f"- 回归护栏（只抓退步，**不决定判定**）：`regression_gap` = fail 合计 + "
          f"逐格分叉（CLI/MCP 状态不一致的格子）+ Σ_通道 max(0, skipped − "
          f"{args.max_skip}) = {failed} + {divergence} + {excess_total} = "
          f"**{regression_gap}**（基线 {args.max_skip}/通道；**护栏通过 ≠ 达标**，"
          "调宽 `--max-skip` 不会让差距消失；逐格分叉是 issue #234 的教训——"
          "skip 总数相同也可能藏着通道分叉）",
          f"- 解释器：`{python}`（已探活 {', '.join(REQUIRED_MODULES)}）",
          f"- 合计：**{total}** 格（CLI + MCP）· passed **{passed}** · "
          f"failed **{failed}** · skipped **{skipped}**"
          f"（豁免 {sum(exempt_skips.values())} + 签字移出 {signed_debt_total} + "
          f"需清理 {needs_cleanup_total}）",
          "- 运行口径（run_options）："
          f"subset={args.subset or '（空=全量）'} · corpus={args.corpus} · "
          f"fidelity={'开' if args.fidelity else '关'}",
          "- per_channel（判定数 needs_cleanup / 护栏数 regression_excess）："
          + " · ".join(
              f"{n} total={per_channel[n]['total']} "
              f"passed={per_channel[n]['passed']} "
              f"skipped={per_channel[n]['skipped']} "
              f"failed={per_channel[n]['failed']} "
              f"exempt={per_channel[n]['exempt']} "
              f"needs_cleanup={per_channel[n]['needs_cleanup']} "
              f"regression_excess={per_channel[n]['regression_excess']}"
              for n in channels)]
    for name, c in channels.items():
        pc = per_channel[name]
        md.append(f"  - {name} 通道：total={c.get('total')} passed={c.get('passed')} "
                  f"failed={c.get('failed')} skipped={pc['skipped']} "
                  f"rc={c.get('returncode')}")
        md.append(f"    - DoD 口径：skip {pc['skipped']} − 豁免 {pc['exempt']} − "
                  f"签字移出 {pc['signed_debt']} = "
                  f"**需清理 {pc['needs_cleanup']}**"
                  + (f" + fail {pc['failed']} → 本通道 gap_units "
                     f"{pc['needs_cleanup'] + pc['failed']}"
                     if pc["failed"] else "（fail 0）"))
        md.append(f"    - 回归护栏：skip {pc['skipped']} vs 基线 {args.max_skip} → "
                  f"超额 {pc['regression_excess']}")
        md.append(f"    - skip 拆分：豁免 {pc['exempt']}（夹具内容依赖）+ "
                  f"签字移出 {pc['signed_debt']}（结构性拒绝，#374）+ "
                  f"需清理 {pc['needs_cleanup']}")
    if divergent_cells:
        md.append(f"- ⚠️ 逐格分叉（channel_divergence）：**{divergence} 格**两通道状态不一致"
                  " —— 同一格 CLI 与 MCP 必须同 pass / 同 skip / 同 fail"
                  "（issue #234：CLI skip / MCP pass 的分叉曾藏在 skip 总数里）")
        for dcell in divergent_cells[:20]:
            sides = {k: v for k, v in dcell.items() if k != "cell"}
            side_txt = " vs ".join(
                f"{name}={side['status']}"
                + (f"[{side['reason'][:40]}]" if side["reason"] else "")
                for name, side in sides.items())
            c0 = dcell["cell"]
            md.append(f"  - `{c0['inp']}→{c0['outp']} ({c0['path']})`：{side_txt}")
        if divergence > 20:
            md.append(f"  - ……其余 {divergence - 20} 格见 JSON 的 divergent_cells")
    md.append("")
    md.append(f"- 豁免 skip（exempt_skips）：CLI {exempt_skips.get('CLI', 0)} · "
              f"MCP {exempt_skips.get('MCP', 0)}"
              " —— **豁免 = 夹具内容依赖，非能力缺陷；"
              "要清掉它们需要补语料（见 docs/NIGHTLY.md）**")
    md.append("  - **豁免项不计入 `gap_units`，但仍原样出现在 skipped 总数里**"
              "（不静默吞掉）；单列只为与「需清理的 skip」分开；pandoc / nbformat "
              "之类环境或能力类跳过**不豁免**，照常计入 `gap_units`；"
              "xliff 跨格式结构性拒绝按 owner 2026-11-19 签字单独移出（见下一节）。")
    for name in channels:
        er = exempt_reasons.get(name) or {}
        if er:
            detail = "、".join(f"{k} ×{v}" for k, v in
                              sorted(er.items(), key=lambda kv: -kv[1]))
            md.append(f"  - {name} 豁免明细：{detail}")
    # —— 结构性拒绝（suite#293）：每格附原因与正确路径；2026-11-19 签字移出 ——
    if structural_total:
        md.append("- 结构性拒绝（structural_refusals）："
                  + " · ".join(f"{n} {len(structural_by_ch.get(n, []))}" for n in channels)
                  + f" = **{structural_total} 格** —— 按设计不可能做：每一个 `xliff2*` "
                  "converter 都是 same-container re-injector（骨架即目标格式，真跨格式需要"
                  f"中性模型/渲染阶段），依据 {STRUCTURAL_REFUSAL_CITATION}。"
                  "**已按 owner 2026-11-19 签字移出 gap 计数（#374）；"
                  "本节仍全量列格，任何新增格都必须重新签字才免**"
                  f"（`still_counted_in_gap_units=false`，`signed_debt_units={signed_debt_total}`）；"
                  f"正确路径：{STRUCTURAL_REFUSAL_CORRECT_PATH}")
        for name in channels:
            for ref in structural_by_ch.get(name, []):
                md.append(f"  - {name} `{ref['inp']}→{ref['outp']} ({ref['path']})`："
                          f"{ref['reason']} → {ref['correct_path']}")
    for name, c in channels.items():
        sup = c.get("options_supported") or {}
        for opt in ("subset", "corpus", "fidelity"):
            if run_opts.get(opt) and not sup.get(opt, True):
                md.append(f"- ⚠️ `{name}` 通道的验证器不支持 `--{opt}`，"
                          "本次未透传（该通道矩阵不含此口径）")
    if args.skip_run and (args.subset or args.fidelity
                          or args.corpus != "minimal"):
        md.append("- ⚠️ `--skip-run`：run_options 只记录请求值，缓存矩阵"
                  "没有按新口径重跑（要真透传就去掉 --skip-run）")
    md_text = "\n".join(md) + "\n"

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md_out:
        Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md_out).write_text(md_text, encoding="utf-8")
    print(md_text)
    return 0 if gap_units == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"环境/用法错误：{type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
