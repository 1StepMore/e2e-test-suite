#!/usr/bin/env python3
"""v9 哨兵 —— 两轮结果包对比，只报「新增红」。

规矩（owner 2026-12-11 定）：
  · 固定 sha 口径：结果包目录名带 `<日期>-<sha7>`，比的是同一套格
  · 固定命令：一律由 run_paper.py 跑，不手敲
  · 固定产物目录：落 dev-assets 归档根，不落 /tmp 或 cache/
  · **只报新增红**，不产「差距清单」、不因为老红格派活

用法：
  python validation/v9/sentinel.py diff --prev <上一轮结果包> --curr <本轮结果包>
退出码：0 = 没有新增红；1 = 有新增红（该开 issue）；2 = 输入有问题。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from judge import judge_cell  # noqa: E402


def states(results: Path, cells: list[dict]) -> dict[str, tuple[str, str]]:
    out = {}
    for cell in cells:
        out[cell["id"]] = judge_cell(cell, results / cell["id"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["diff"])
    ap.add_argument("--manifest", default=str(Path(__file__).with_name("manifest.yaml")))
    ap.add_argument("--prev", required=True)
    ap.add_argument("--curr", required=True)
    args = ap.parse_args()

    man = yaml.safe_load(Path(args.manifest).read_text(encoding="utf-8"))
    cells = man["cells"]
    prev_dir, curr_dir = Path(args.prev).resolve(), Path(args.curr).resolve()
    for d in (prev_dir, curr_dir):
        if not d.is_dir():
            print(f"结果包不存在: {d}", file=sys.stderr)
            return 2

    prev = states(prev_dir, cells)
    curr = states(curr_dir, cells)

    new_red, fixed, still_red = [], [], []
    for cid in curr:
        p_state, p_why = prev[cid]
        c_state, c_why = curr[cid]
        if c_state == "red" and p_state != "red":
            new_red.append((cid, c_why, p_state))
        elif c_state != "red" and p_state == "red":
            fixed.append((cid, c_state, p_why))
        elif c_state == "red":
            still_red.append((cid, c_why))

    print(f"=== v9 哨兵 diff ===")
    print(f"上一轮: {prev_dir.name}")
    print(f"本轮  : {curr_dir.name}")
    print(f"新增红 {len(new_red)} · 转好 {len(fixed)} · 老红 {len(still_red)}")
    if new_red:
        print("\n--- 新增红（该开 issue）---")
        for cid, why, was in new_red:
            print(f"  ❌ {cid}: {why}  (上一轮: {was})")
    if fixed:
        print("\n--- 转好 ---")
        for cid, now, was in fixed:
            print(f"  ✅ {cid}: {now}  (上一轮红: {was})")
    if still_red and not new_red:
        print("\n老红格不派活（哨兵只盯新增红）")
    return 1 if new_red else 0


if __name__ == "__main__":
    raise SystemExit(main())
