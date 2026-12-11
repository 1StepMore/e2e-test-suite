#!/usr/bin/env python3
"""v9 卷执行器 —— 逐格跑、逐格落盘，产出「四件套」结果包。

每格写进 <out>/<cell_id>/：
  cmd.txt        实际跑的命令（原样可粘）
  rc.txt         退出码
  stdout.tail / stderr.tail   最后 40 行
  artifacts.txt  命中的产物路径（每行一个，相对仓根）
  assert.json    {"passed": bool, "detail": "..."}
  conclusion.txt 一句人话（**执行器不代写** —— 缺了判读脚本算红）

⛔ 格（manifest 里声明了 blocked）不跑，写 status.json 记归属与声明行。

用法：
  python validation/v9/run_paper.py --out /path/to/results [--only ID ...]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import tempfile
import shutil
import sys
from pathlib import Path

import yaml


def resolve(expr: str, ctx: dict) -> str:
    return expr.format(**ctx)


def dig(data, path: str):
    """'rows[0].reached' -> data['rows'][0]['reached']"""
    cur = data
    for part in path.replace("[", ".[").split("."):
        if not part:
            continue
        if part.startswith("[") and part.endswith("]"):
            cur = cur[int(part[1:-1])]
        else:
            cur = cur[part]
    return cur


def evaluate(cell: dict, repo_root: Path, out_dir: Path, rc: int, ctx: dict) -> dict:
    spec = cell.get("assert") or {}
    if "rc" in spec:
        ok = rc == spec["rc"]
        return {"passed": ok, "detail": f"rc={rc} (need {spec['rc']})"}
    if "json" in spec:
        jp = Path(resolve(spec["json"], ctx))
        if not jp.is_absolute():
            jp = repo_root / jp
        if not jp.exists():
            return {"passed": False, "detail": f"缺少断言输入 {jp}"}
        data = json.loads(jp.read_text(encoding="utf-8"))
        try:
            got = dig(data, spec["path"])
        except Exception as exc:  # noqa: BLE001
            return {"passed": False, "detail": f"取 {spec['path']} 失败: {exc}"}
        detail = f"{spec['path']}={got!r}"
        # 行级断言时把该行自己的 detail 一并留下：判读要看「为什么不是 L3」
        if spec["path"].startswith("rows["):
            try:
                row_detail = dig(data, spec["path"].split(".", 1)[0] + ".detail")
                if row_detail:
                    detail += f" | row.detail={str(row_detail)[:240]}"
            except Exception:  # noqa: BLE001
                pass
        ok = True
        if "equals" in spec and got != spec["equals"]:
            ok = False
            detail += f" (need {spec['equals']!r})"
        if "min" in spec:
            floor = spec["min"]
            mv = dig(data, floor["path"])
            detail += f"; {floor['path']}={mv!r} (need >= {floor['value']})"
            if not isinstance(mv, (int, float)) or mv < floor["value"]:
                ok = False
        return {"passed": ok, "detail": detail}
    return {"passed": rc == 0, "detail": f"rc={rc} (无显式断言)"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(Path(__file__).with_name("manifest.yaml")))
    ap.add_argument("--out", required=True, help="结果包目录")
    ap.add_argument("--only", action="append", default=None, help="只跑指定 cell id（可重复）")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--seed-dir", default=None,
                    help="seeds/<repo>/ 的树会在跑该仓的格之前拷进仓根（干净房间用）")
    ap.add_argument("--home", default=None, help="把 HOME 指到空目录（干净房间用）")
    args = ap.parse_args()

    man = yaml.safe_load(Path(args.manifest).read_text(encoding="utf-8"))
    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()}
    for k in (man.get("env_unset") or []):
        env.pop(k, None)
    for k, v in (man.get("env") or {}).items():
        try:
            env[k] = str(v).format(**man["repos"])
        except (KeyError, IndexError):
            env[k] = str(v)

    if args.home:
        home = Path(args.home)
        home.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(home.resolve())

    seeded: set[str] = set()
    cells = man["cells"]
    if args.only:
        cells = [c for c in cells if c["id"] in set(args.only)]
    if not cells:
        print("没有匹配的格", file=sys.stderr)
        return 2

    for cell in cells:
        cid = cell["id"]
        cell_dir = out_root / cid
        cell_dir.mkdir(parents=True, exist_ok=True)
        repo_root = Path(man["repos"][cell["repo"]])

        if cell.get("blocked"):
            (cell_dir / "status.json").write_text(
                json.dumps({"blocked": cell["blocked"]}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[{cid}] ⛔ {cell['blocked'].get('quadrant')} — {cell['blocked'].get('skip_reason')}")
            continue

        if args.seed_dir and cell["repo"] not in seeded:
            src = Path(args.seed_dir) / cell["repo"]
            if src.is_dir():
                import shutil
                for item in src.iterdir():
                    dst = repo_root / item.name
                    if item.is_dir():
                        shutil.copytree(item, dst, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, dst)
                print(f"[seed] {cell['repo']} <- {src}")
            seeded.add(cell["repo"])

        art_dir = cell_dir / "artifacts"
        our = {"out": str(art_dir)}
        entry = resolve(cell["entry"], our)
        pythons = man.get("pythons") or {}
        py = pythons.get(cell["repo"], args.python)
        cmd = f"{py} {entry}" if cell.get("runner") == "python" else entry
        (cell_dir / "cmd.txt").write_text(cmd + "\n", encoding="utf-8")

        cell_tmp = cell_dir / "tmp"
        cell_tmp.mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = str(cell_tmp)

        print(f"[{cid}] 跑: {cmd}")
        try:
            proc = subprocess.run(cmd, shell=True, cwd=repo_root, env=env,
                                  capture_output=True, text=True, timeout=args.timeout)
            rc, so, se = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            # TimeoutExpired 的 stdout/stderr 是 bytes（即使 text=True），必须先解码
            def _txt(x):
                if isinstance(x, bytes):
                    return x.decode("utf-8", "replace")
                return x or ""
            rc, so, se = 124, _txt(exc.stdout), _txt(exc.stderr) + "\nTIMEOUT"

        (cell_dir / "rc.txt").write_text(f"{rc}\n", encoding="utf-8")
        (cell_dir / "stdout.tail").write_text("\n".join((so or "").splitlines()[-40:]), encoding="utf-8")
        (cell_dir / "stderr.tail").write_text("\n".join((se or "").splitlines()[-40:]), encoding="utf-8")

        ctx = {"out": str(art_dir)}
        pattern = cell.get("artifact_glob")
        hits: list[str] = []
        if pattern:
            pat = resolve(pattern, ctx)
            abs_pat = pat if os.path.isabs(pat) else str(repo_root / pat)
            hits = sorted(glob.glob(abs_pat, recursive=True))[:50]
        # 组合面 scenario 的产物落在 tier-1 沙箱（TMPDIR/omni_val/...），
        # 必须复制进结果包，否则证据留在 /tmp 里、判读器看不见。
        for pat_tpl in (cell.get("sandbox_copy") or []):
            pat = resolve(pat_tpl, {"out": str(art_dir)})
            if not os.path.isabs(pat):
                pat = os.path.join(str(cell_tmp), pat)
            for src in glob.glob(pat, recursive=True):
                srcp = Path(src)
                if not srcp.is_file():
                    continue
                rel = srcp.relative_to(tempfile.gettempdir())
                dst = art_dir / "sandbox" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(srcp, dst)
                hits.append(str(dst))
        hits = sorted(set(hits))[:80]
        (cell_dir / "artifacts.txt").write_text("\n".join(hits) + ("\n" if hits else ""), encoding="utf-8")

        verdict = evaluate(cell, repo_root, cell_dir, rc, ctx)
        (cell_dir / "assert.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[{cid}] rc={rc} assert={'PASS' if verdict['passed'] else 'FAIL'} — {verdict['detail']}")

    print(f"\n结果包: {out_root}")
    print("下一步：逐格打开产物写 conclusion.txt（执行器不代写），然后跑 judge.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
