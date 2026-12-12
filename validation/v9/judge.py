#!/usr/bin/env python3
"""v9 卷判读器 —— 对一份结果包输出格数统计与红格清单，exit 0/1。

判据（缺一判红）：
  · 非 ⛔ 格必须有 cmd.txt / rc.txt / assert.json / artifacts.txt（非空）/ conclusion.txt（非空，且不是 PENDING）
  · rc 必须与断言一致（断言 PASS 且 rc==0）
  · ⛔ 格必须有 status.json，且含 quadrant + declared_at + skip_reason（声明内状态，不算红）

用法：
  python validation/v9/judge.py --results /path/to/results
退出码：0 全绿；1 有红格。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml


def load_cells(manifest: Path) -> list[dict]:
    man = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    return man["cells"]


def judge_cell(cell: dict, cell_dir: Path) -> tuple[str, str]:
    """-> (state, reason)；state ∈ green/blocked/red

    环境缺判据：先算失败面，再谈环境缺；有失败且失败输出不在声明列表 ⇒ red。
    """
    if not cell_dir.is_dir():
        return "red", "没有结果目录（这一格根本没跑）"

    if cell.get("blocked"):
        st = cell_dir / "status.json"
        if not st.is_file():
            return "red", "声明是 ⛔ 但没有 status.json"
        try:
            data = json.loads(st.read_text(encoding="utf-8")).get("blocked") or {}
        except Exception as exc:  # noqa: BLE001
            return "red", f"status.json 读不了: {exc}"
        missing = [k for k in ("quadrant", "declared_at", "skip_reason") if not data.get(k)]
        if missing:
            return "red", f"⛔ 格缺归属字段: {', '.join(missing)}"
        return "blocked", f"⛔ {data['quadrant']} @ {data['declared_at']}:{data.get('line','-')}"

    missing = []
    for name in ("cmd.txt", "rc.txt", "assert.json", "artifacts.txt"):
        if not (cell_dir / name).is_file():
            missing.append(name)
    if missing:
        return "red", f"缺件: {', '.join(missing)}"

    try:
        assert_info = json.loads((cell_dir / "assert.json").read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return "red", f"assert.json 读不了: {exc}"

    # 声明过「依赖来源数据」且产物是空状态 ⇒ 归 数据缺（不是红，也不是通过）
    detail_txt = str(assert_info.get("detail", ""))
    declared = cell.get("quadrant_if_empty")
    if declared and "is_no_data_product" in detail_txt:
        return "blocked", (f"⛔ {declared}（空状态产品：这一轮没有来源数据）"
                           f" @ manifest {cell['id']}.quadrant_if_empty")

    # 声明过「本机缺某个环境件」⇒ 归 环境缺（不是红）。
    # 先算失败面，再谈环境缺：marker 命中只是降级的必要条件，
    # 只有失败面为空、或失败输出全在 env_missing_outputs 里，才允许降级。
    env_markers = cell.get("env_missing_markers") or []
    env_quadrant = cell.get("quadrant_if_env_missing")
    if env_quadrant:
        hay = [detail_txt]
        for fname in ("stdout.tail", "stderr.tail"):
            fp = cell_dir / fname
            if fp.is_file():
                hay.append(fp.read_text(encoding="utf-8", errors="replace"))
        haystack = "\n".join(hay)
        hit = next((m for m in env_markers if m in haystack), None)
        if hit:
            only_outp = cell.get("env_missing_outputs") or []
            matrix = cell_dir / "artifacts" / "matrix.json"
            bad: set | None = None
            if matrix.is_file():
                try:
                    m = json.loads(matrix.read_text(encoding="utf-8"))
                    bad = {c.get("outp") for c in m.get("cells", [])
                           if c.get("status") == "fail"}
                except Exception:  # noqa: BLE001
                    bad = None  # 读不到 ⇒ 视为有失败（fail-closed）
            # 没配 env_missing_outputs ⇒ marker 不足以降级（fail-closed）
            if only_outp and bad is not None and (not bad or bad <= set(only_outp)):
                return "blocked", (f"⛔ {env_quadrant}（本机缺环境件，指纹: {hit}"
                                   f"{'，失败面: ' + str(sorted(map(str, bad))) if bad else ''}）"
                                   f" @ manifest {cell['id']}.env_missing_markers")
            return "red", (f"有失败且失败面不在声明的环境缺输出内"
                           f"（matrix failed="
                           f"{sorted(map(str, bad)) if bad is not None else '读不到'}，"
                           f"声明: {only_outp or '未配置'}）；断言: {detail_txt}")

        # 结构化判据：整格唯一的失败面就是某个已声明的输出格式 ⇒ 环境缺
        only_outp = cell.get("env_missing_outputs") or []
        matrix = cell_dir / "artifacts" / "matrix.json"
        if only_outp and matrix.is_file():
            try:
                m = json.loads(matrix.read_text(encoding="utf-8"))
                bad = {c.get("outp") for c in m.get("cells", []) if c.get("status") == "fail"}
            except Exception:  # noqa: BLE001
                bad = set()
            if bad and bad <= set(only_outp):
                return "blocked", (f"⛔ {env_quadrant}（唯一失败面是 {sorted(bad)}，本机缺对应引擎）"
                                   f" @ manifest {cell['id']}.env_missing_outputs")

    arts = (cell_dir / "artifacts.txt").read_text(encoding="utf-8").strip()
    if not arts:
        return "red", "产物 0 件（断言说通过也不行：判据是打开产物读得到）"

    if (cell_dir / "conclusion.txt").is_file():
        concl = (cell_dir / "conclusion.txt").read_text(encoding="utf-8").strip()
    else:
        concl = ""
    if not concl or concl.upper().startswith("PENDING"):
        return "red", "缺「我读到的是什么」（conclusion.txt 空或仍是 PENDING）"

    rc = (cell_dir / "rc.txt").read_text(encoding="utf-8").strip()
    if rc != "0":
        return "red", f"rc={rc}"
    if not assert_info.get("passed"):
        return "red", f"断言失败: {detail_txt}"
    return "green", assert_info.get("detail", "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(Path(__file__).with_name("manifest.yaml")))
    ap.add_argument("--results", required=True)
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()

    cells = load_cells(Path(args.manifest))
    root = Path(args.results).resolve()
    if not root.is_dir():
        print(f"结果包不存在: {root}", file=sys.stderr)
        return 2

    green, blocked, reds = [], [], []
    for cell in cells:
        state, reason = judge_cell(cell, root / cell["id"])
        if state == "green":
            green.append((cell["id"], reason))
        elif state == "blocked":
            blocked.append((cell["id"], reason))
        else:
            reds.append((cell["id"], reason))

    total = len(cells)
    print(f"=== v9 判读 · {root} ===")
    print(f"格数 {total} = 绿 {len(green)} + ⛔ {len(blocked)} + 红 {len(reds)}")
    print(f"覆盖率(绿/非⛔) {len(green)}/{total - len(blocked)}"
          + (f" = {100.0 * len(green) / (total - len(blocked)):.0f}%" if total > len(blocked) else ""))
    if args.verbose:
        for cid, why in green:
            print(f"  ✅ {cid}: {why}")
    for cid, why in blocked:
        print(f"  ⛔ {cid}: {why}")
    if reds:
        print("\n--- 红格清单 ---")
        for cid, why in reds:
            print(f"  ❌ {cid}: {why}")
    else:
        print("\n红格 0")
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
