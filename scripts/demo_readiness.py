#!/usr/bin/env python3
"""demo_readiness.py — 五仓 × 六面 = 30 格 + 第七面跨仓链 4 格 = 34 格的「demo 可交付」尺子。

这一格的唯一职责：**测量**，不改任何产品代码。
每格 = 一条命令（或一条静态断言）+ 一个 assert + 证据路径 + 一句人话。

状态语义（四态，别混）：
  green   断言通过
  red     断言存在且失败 —— 这是产品缺陷，必须提 issue
  blocked 环境缺（仓/venv/二进制/凭据不在），不是产品缺陷；已声明的记 ⛔
  todo    这一格**尺子本身还没造出来**（还没有能判的断言）——
          不许把 todo 算成 green，也不许把它伪装成红

用法：
  python scripts/demo_readiness.py                 # 人读表格
  python scripts/demo_readiness.py --json          # 机读（含逐格证据路径）
  python scripts/demo_readiness.py --face L1       # 只跑一面（S1 收口用）
  python scripts/demo_readiness.py --only ai-L1,ol-L3
  python scripts/demo_readiness.py --md out.md --out-dir <dir>   # 写证据
退出码：全绿 0；有 red / todo 1；只有 blocked 且都声明过 0。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

WORKSPACE_FALLBACK = Path("/mnt/d/Hermes-Workspace")


def default_workspace(script_file: Path | str | None = None) -> Path:
    """Workspace root holding ``01-Projects/``: env, else derive from this repo.

    ``HERMES_WORKSPACE`` wins when set (unchanged behaviour). Otherwise walk up
    from this script: ``scripts/`` < ``e2e-test-suite/`` < ``01-Projects/`` <
    workspace root; use it only if ``<root>/01-Projects`` exists, else fall
    back to the historical ``/mnt/d/Hermes-Workspace`` WSL path.
    """
    env = os.environ.get("HERMES_WORKSPACE")
    if env:
        return Path(env)
    here = Path(script_file) if script_file is not None else Path(__file__)
    derived = here.resolve().parents[3]
    if (derived / "01-Projects").is_dir():
        return derived
    return WORKSPACE_FALLBACK


WS = default_workspace()
PROJ = WS / "01-Projects"
DEV = WS / "00-Records/dev-assets"

# 第七面「跨仓链」的格不属于任何单个仓，Cell.repo 里用的是一个伪仓名。
# 它照常进 repo_states（读数里看得见），但不参与读数信封判定：否则一座满格的
# run 会永远因为「跨仓链: 仓不在」被判 UNVERIFIED。
PSEUDO_REPOS = {"跨仓链"}


# ─────────────────────────── 断言 ───────────────────────────
@dataclass
class A:
    """一条断言。kind 决定 spec 怎么用。"""

    label: str
    kind: str  # cmd | file | absent_file | grep | yaml_count | todo
    spec: dict = field(default_factory=dict)
    human: str = ""  # 这句是给主人看的：为什么它能判
    timeout: int = 180


ENGINE_AGENT = "agent"  # 默认形态：engine=agent，0 key，不注入 llm env
ENGINE_PIN_LLM = "pin-llm"  # 旧路对照：显式 pin *_LLM_ENGINE=llm（需要模型产出内容）
LLM_ENGINE_VARS = ("AUTOINFO_LLM_ENGINE", "OL_LLM_ENGINE", "AUTOMEDIA_LLM_ENGINE")


@dataclass
class Cell:
    id: str
    face: str
    repo: str
    title: str
    asserts: list[A]
    declared: bool = False  # ⛔ 已由 owner 声明（凭据缺等）
    note: str = ""
    engine: str = ENGINE_AGENT  # agent | pin-llm（见 docs/dev/readiness-engine-groups.md）


def repo_path(name: str) -> Path:
    return PROJ / name


def _ol_probe_config() -> Path:
    """一份「引用必然未设置的变量」的 OL config 副本。

    为什么不用「真·零凭据」：`ol` 会从**包根**加载 `.env`（不是 cwd），
    仓根那份 `.env` 里有真 key，`env -i` 也拦不住 ⇒ 在仓内永远复现不出「没 key」。
    但这条断言要测的能力是「doctor 能不能识别未解析变量」，所以换成确定性输入：
    把副本里的 `api_key: ${...}` 全替换成 `${OL_PROBE_UNSET_XYZ}`，未解析必然发生。
    """
    src = repo_path("Omni_Localizer") / "config" / "default.yaml"
    dst = Path(tempfile.gettempdir()) / "omni-neutral-cwd" / "ol-probe-config.yaml"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_file():
        text = src.read_text(encoding="utf-8")
        text = re.sub(r"(\bapi_key:\s*)\$\{[^}]+\}", r"\1${OL_PROBE_UNSET_XYZ}", text)
        dst.write_text(text, encoding="utf-8")
    return dst


def _ai_probe_dir(kind: str) -> Path:
    """AutoInfo 错配注入点：一个只含 llm 段的最小 config。

    kind = "dead" ⇒ base_url 指向必然拒绝连接的端口；
    kind = "nokey" ⇒ api_key 为空串。
    """
    d = Path(tempfile.gettempdir()) / f"ai-l2probe-{kind}"
    cfg_dir = d / ".autoinfo"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    base = (
        "project:\n"
        "  name: AutoInfo\n"
        "domains:\n"
        "  - name: medical-research\n"
        "    active: true\n"
        "    sources:\n"
        "      - name: pubmed\n"
        "        type: api\n"
        "        url: https://eutils.ncbi.nlm.nih.gov/entrez/eutils/\n"
        "        quality_tier: 1\n"
        "        tos_classification: open\n"
        "        frequency: daily\n"
        "        access: free\n"
        "        rate_limit: 3\n"
    )
    if kind == "dead":
        body = base + (
            "llm:\n"
            "  engine: llm\n"
            "  provider: openai\n"
            "  model: deepseek-v4-flash\n"
            "  api_key: ***\n"
            "  base_url: http://127.0.0.1:9/v1\n"
            "  judgment_model: openai/deepseek-v4-flash\n"
        )
    else:
        body = base + (
            "llm:\n"
            "  engine: llm\n"
            "  provider: openai\n"
            "  model: deepseek-v4-flash\n"
            '  api_key: ""\n'
            "  judgment_model: openai/deepseek-v4-flash\n"
        )
    cfg = cfg_dir / "config.yaml"
    if not cfg.is_file() or cfg.read_text(encoding="utf-8") != body:
        cfg.write_text(body, encoding="utf-8")
    return d


def _am_probe_dir() -> Path:
    """AutoMedia 错配注入点用的中性目录（无 .automedia/、无 .env）。"""
    d = Path(tempfile.gettempdir()) / "am-l2probe"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _opp_probe_dir() -> Path:
    """OPP 错配注入点用的临时目录（含一份缺必需键的 config）。"""
    d = Path(tempfile.gettempdir()) / "opp-l2probe"
    d.mkdir(parents=True, exist_ok=True)
    bad = d / "bad-config.yaml"
    body = "# 缺 html / ocr 等必需键，且不是一份合法 config\nllm:\n  provider: nowhere\n"
    if not bad.is_file() or bad.read_text(encoding="utf-8") != body:
        bad.write_text(body, encoding="utf-8")
    (d / "out").mkdir(parents=True, exist_ok=True)
    return d


def _opp_probe_input() -> Path:
    """一份仓内自带的合法 docx（OPP 不接受 md 作输入）。"""
    return repo_path("Omni_Pre_Processor") / "batch_test" / "phase0_office" / "with_lists.docx"


def _opp_unwritable_dir() -> str:
    """``--output-dir`` 的跨平台「必然不可写」假设。

    POSIX 用 ``/proc/nope``：/proc 是 procfs，建不了子目录。Windows 上没有
    /proc（会被当成可建的 ``C:\\proc\\nope``），所以改用一个**已存在的普通文件**：
    OPP 的 _prepare_output_dir 对它 mkdir 抛 FileExistsError ⇒
    OPP_OUTPUT_UNWRITABLE + rc=1（断言语义不变）。
    """
    if os.name == "nt":
        return str(_opp_probe_input())
    return "/proc/nope"


def _orf_probe_dir() -> Path:
    """ORF 错误码分支用的干净工作目录（带一份合法输入）。

    为什么不直接在仓里跑：仓根/仓内 cwd 会命中仓库自带的模板与缓存，
    量到的不是「用户装完后在任意目录跑」的现场。
    """
    d = Path(tempfile.gettempdir()) / "orf-l2probe"
    d.mkdir(parents=True, exist_ok=True)
    src = d / "in.md"
    body = "# probe\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    if not src.is_file() or src.read_text(encoding="utf-8") != body:
        src.write_text(body, encoding="utf-8")
    return d


def _neutral_cwd() -> Path:
    """一个既不属于任何仓、也没有 .env/config 的目录。

    为什么需要：多个产品的配置查找都是「从 cwd 往上找」，仓根往往躺着开发机的
    `.env` / `config/local.yaml`。在仓内跑「缺配置时应报错」的断言，等于在**开发机现场**
    验**用户现场**——会得到假绿或假红。断言要测「用户拿到它时看到什么」，就在这里跑。
    """
    d = Path(tempfile.gettempdir()) / "omni-neutral-cwd"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _remote_main_sha(d: Path) -> str:
    """远端 main 的 sha（读数信封用）。本地 origin/main 可能是旧的，不拿来判。

    先 gh api（本机可用），再 git ls-remote；都拿不到返回空串 ⇒ 信封判 UNVERIFIED。
    """
    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"], cwd=str(d), capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        url = ""
    m = re.search(r"github\.com[:/]([^/]+)/(.+?)(?:\.git)?/?$", url)
    if m:
        owner, name = m.group(1), m.group(2)
        try:
            r = subprocess.run(
                ["gh", "api", f"repos/{owner}/{name}/commits/main", "--jq", ".sha"],
                capture_output=True, text=True, timeout=20,
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except Exception:
            pass
    try:
        r = subprocess.run(
            ["git", "ls-remote", "origin", "refs/heads/main"],
            cwd=str(d), capture_output=True, text=True, timeout=25,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.split()[0]
    except Exception:
        pass
    return ""


def repo_state(repo: str) -> dict:
    """记录被测量的仓在什么状态（没有 sha 的读数不可复算）。

    读数信封（E2）：head 完整 sha + remote_main + on_remote_main —— 被测树是否
    等于远端 main 由这里判，不靠人事后拿 gh 手比（2026-12-16 就因此作废过整轮）。
    """
    d = repo_path(repo)
    if not (d / ".git").exists():
        return {"repo": repo, "present": False}

    def g(*args):
        r = run_cmd(["git", *args], d, 15)
        return r["out"].strip()

    head = g("rev-parse", "HEAD")
    remote_main = _remote_main_sha(d)
    return {
        "repo": repo,
        "present": True,
        "branch": g("rev-parse", "--abbrev-ref", "HEAD"),
        "sha": head[:7],
        "head": head,
        "remote_main": remote_main,
        "on_remote_main": bool(remote_main) and head == remote_main,
        # 本地协作产物不算脏：dispatch_fix.sh 用 flock 打开的标记文件；
        # .venv/.venv_win/.venv_ol 是隔离跑法或各平台解释器装进来的，不算脏
        "dirty": bool(
            g(
                "status",
                "--porcelain",
                "--",
                ".",
                ":(exclude).coding-agent.lock",
                ":(exclude).venv",
                ":(exclude).venv_win",
                ":(exclude).venv_ol",
            )
        ),
    }


def _win_bin_candidates(repo: str, name: str) -> list[Path]:
    """Windows venv 布局的候选：仓内 .venv_win 优先，其次 e2e 的 .venv_win。

    e2e 的 .venv_win 是 setup_dev.ps1 建的，成员包（ol/opp/orf）装在里面；
    Windows venv 的入口在 Scripts/ 下，且多数 CLI 带 .exe 后缀。
    """
    scripts = repo_path(repo) / ".venv_win" / "Scripts"
    e2e_scripts = repo_path("e2e-test-suite") / ".venv_win" / "Scripts"
    return [scripts / f"{name}.exe", scripts / name, e2e_scripts / f"{name}.exe"]


def _first_existing(cands: list[Path]) -> Path:
    for p in cands:
        if p.exists():
            return p
    return cands[0]  # 都不在：返回第一候选，报错 detail 才显示实际找过的路径


def bin_of(repo: str, name: str) -> Path:
    if os.name == "nt":
        return _first_existing(_win_bin_candidates(repo, name))
    return repo_path(repo) / ".venv" / "bin" / name


def py_of(repo: str) -> Path:
    if os.name == "nt":
        return _first_existing(_win_bin_candidates(repo, "python"))
    return repo_path(repo) / ".venv" / "bin" / "python"


# ─────────────────────────── 执行 ───────────────────────────
def run_cmd(
    argv: list[str],
    cwd: Path,
    timeout: int,
    env_extra: dict | None = None,
    env_unset: list[str] | None = None,
    env_isolate: bool = False,
    engine: str | None = None,
):
    if env_isolate:
        # 「零凭据」断言必须跑在干净环境里：否则量到的是**我这台机器**的 key，
        # 不是用户装完看到的现场（实测：开发 shell 里 4 个变量 unset 了，
        # 仍有别的 *_API_KEY 把 config 里的 ${VAR} 填满 ⇒ doctor 说 ok）。
        home = Path(tempfile.gettempdir()) / "omni-isolated-home"
        home.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        if os.name == "nt":
            # Windows 的 Python 读 USERPROFILE 而不是 HOME；TEMP/TMP 也指到
            # 隔离 home 下，否则临时文件/缓存会写回真实用户目录。
            tmp = home / "tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            env["USERPROFILE"] = str(home)
            env["TEMP"] = str(tmp)
            env["TMP"] = str(tmp)
            # 系统变量必须继承，否则子进程连 import asyncio 都会失败：
            # _overlapped 的 WSAStartup 缺 SystemRoot/windir 时抛
            # OSError [WinError 10106]（Winsock 初始化失败）。
            # 仍然只放白名单 + 这些系统变量，绝不整份 copy os.environ
            # （隔离目的=不量到本机的 *_API_KEY）。
            for var in (
                "SystemRoot",
                "windir",
                "SystemDrive",
                "COMSPEC",
                "PATHEXT",
                "PROCESSOR_ARCHITECTURE",
                "NUMBER_OF_PROCESSORS",
                "PROGRAMDATA",
                "APPDATA",
                "LOCALAPPDATA",
                "OS",
            ):
                if var in os.environ:
                    env[var] = os.environ[var]
    else:
        env = dict(os.environ)
    for k in env_unset or []:
        env.pop(k, None)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("NO_COLOR", "1")
    # never leak the host interpreter's import path into product venvs
    # (a foreign `mcp` package shadows the product's and breaks `serve`)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.setdefault("TERM", "dumb")
    # Engine form is per cell (#589): the products default to engine=agent
    # (BYOM, 0 key). Do not inject llm globally.
    # - engine == "llm": pin all three *_LLM_ENGINE=llm (old user-selectable path).
    # - None (default): leave any *_LLM_ENGINE unset so the product default
    #   (agent) is what gets measured; strip inherited host values too.
    if engine == "llm":
        for _k in LLM_ENGINE_VARS:
            env[_k] = "llm"
    else:
        for _k in LLM_ENGINE_VARS:
            env.pop(_k, None)
    if env_extra:
        env.update(env_extra)
    t0 = time.time()
    try:
        p = subprocess.run(
            argv, cwd=str(cwd), timeout=timeout, capture_output=True, text=True, env=env
        )
        return {
            "rc": p.returncode,
            "out": (p.stdout or "") + (p.stderr or ""),
            "secs": round(time.time() - t0, 1),
        }
    except subprocess.TimeoutExpired as e:
        return {
            "rc": 124,
            "out": (e.stdout or "") if isinstance(e.stdout, str) else "",
            "secs": round(time.time() - t0, 1),
            "timeout": True,
        }
    except FileNotFoundError as e:
        return {"rc": 127, "out": f"FileNotFoundError: {e}", "secs": 0, "missing": True}


MISSING_SIG = re.compile(
    r"command not found|FileNotFoundError|No such file or directory|ModuleNotFoundError", re.I
)


def eval_assert(a: A, outdir: Path, engine: str | None = None):
    """返回 (status, detail, evidence_text)。

    ``engine`` 是本格的形态（``agent`` / ``pin-llm``）；pin-llm 格才把
    ``*_LLM_ENGINE`` pin 成 ``llm``。
    """
    run_engine = "llm" if engine == ENGINE_PIN_LLM else None
    if a.kind == "todo":
        return "todo", a.spec.get("why", "断言未实现"), ""

    if a.kind == "cmd":
        argv = [str(x) for x in a.spec["argv"]]
        cwd = Path(a.spec.get("cwd", "."))
        if not cwd.exists():
            return "blocked", f"cwd 不存在：{cwd}", ""
        exe = Path(argv[0])
        if "/" in str(exe) and not exe.exists():
            return "blocked", f"可执行不存在：{exe}", ""
        r = run_cmd(
            argv,
            cwd,
            a.timeout,
            a.spec.get("env"),
            a.spec.get("env_unset"),
            a.spec.get("env_isolate", False),
            engine=run_engine,
        )
        ev = (
            f"$ {' '.join(argv)}\n"
            f"(engine={engine or ENGINE_AGENT}, rc={r['rc']}, {r['secs']}s)\n{r['out']}"
        )
        expect = a.spec.get("expect_rc", 0)
        if r["rc"] == 124:
            return "red", f"超时 {a.timeout}s（rc=124）", ev
        if r["rc"] == 127 or (r["rc"] != expect and MISSING_SIG.search(r["out"])):
            return "blocked", f"环境缺：{r['out'].strip().splitlines()[:1]}", ev
        if r["rc"] != expect:
            return "red", f"rc={r['rc']}（期望 {expect}）", ev
        pat = a.spec.get("must_contain")
        if pat and not re.search(pat, r["out"], re.M):
            return "red", f"输出里没有 /{pat}/", ev
        pat2 = a.spec.get("must_not_contain")
        if pat2 and re.search(pat2, r["out"], re.M):
            return "red", f"输出里出现了不该有的 /{pat2}/", ev
        return "green", f"rc=0，{r['secs']}s", ev

    if a.kind == "file":
        p = Path(a.spec["path"])
        if not p.exists():
            return "red", f"文件不存在：{p}", ""
        txt = p.read_text(encoding="utf-8", errors="replace")
        ev = f"# {p}  ({len(txt)} chars)\n" + "\n".join(txt.splitlines()[:15])
        pat = a.spec.get("must_contain")
        if pat and not re.search(pat, txt, re.M):
            return "red", f"文件里没有 /{pat}/", ev
        return "green", f"{len(txt)} chars", ev

    if a.kind == "absent_file":
        p = Path(a.spec["path"])
        if p.exists():
            return "red", f"文件仍存在（应已删除）：{p}", f"# {p} exists"
        return "green", f"文件已不存在：{p}", f"# {p} absent"

    if a.kind == "grep":
        root = Path(a.spec["root"])
        if not root.exists():
            return "blocked", f"目录不存在：{root}", ""
        pat = re.compile(a.spec["pattern"], re.M)
        hits, files = 0, []
        glob = a.spec.get("glob", "*.py")
        for f in root.rglob(glob):
            if any(part in {".venv", "node_modules", "__pycache__", ".git"} for part in f.parts):
                continue
            try:
                t = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            n = len(pat.findall(t))
            if n:
                hits += n
                files.append(f"{f.relative_to(root)}×{n}")
        need = a.spec.get("min", 1)
        ev = f"# grep /{a.spec['pattern']}/ in {root}/{glob} → {hits} hits\n" + "\n".join(
            files[:20]
        )
        if hits < need:
            return "red", f"命中 {hits} < 期望 {need}", ev
        return "green", f"命中 {hits}", ev

    if a.kind == "yaml_count":
        try:
            import yaml  # noqa: PLC0415
        except ImportError:
            return "blocked", "缺 pyyaml", ""
        p = Path(a.spec["path"])
        if not p.exists():
            return "red", f"文件不存在：{p}", ""
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        node = d
        for k in a.spec["path_keys"]:
            node = node[k]
        n = len(node)
        ev = f"# {p} keys={a.spec['path_keys']} → {n} 项"
        want = a.spec.get("expect")
        if want is not None and n != want:
            return "red", f"{n} 项（期望 {want}）", ev
        return "green", f"{n} 项", ev

    if a.kind == "yaml_dim_sum":
        try:
            import yaml  # noqa: PLC0415
        except ImportError:
            return "blocked", "缺 pyyaml", ""
        p = Path(a.spec["path"])
        if not p.exists():
            return "red", f"文件不存在：{p}", ""
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        node = d
        for k in a.spec["path_keys"]:
            node = node[k]
        field = a.spec.get("field", "items")
        total = sum(len(x.get(field) or []) for x in node)
        per = ", ".join(str(len(x.get(field) or [])) for x in node)
        ev = f"# {p} keys={a.spec['path_keys']} dims={len(node)} items=[{per}] total={total}"
        if a.spec.get("expect_dims") is not None and len(node) != a.spec["expect_dims"]:
            return "red", f"{len(node)} 维（期望 {a.spec['expect_dims']}）", ev
        if a.spec.get("expect_total") is not None and total != a.spec["expect_total"]:
            return "red", f"共 {total} 项（期望 {a.spec['expect_total']}）", ev
        return "green", f"{len(node)} 维 / {total} 项", ev

    return "blocked", f"未知断言类型 {a.kind}", ""


# ─────────────────────── 34 格（六面 + 跨仓链）───────────────────────
def cells() -> list[Cell]:
    ai, am, ol, opp, orf = (
        "AutoInfo",
        "AutoMedia-repo",
        "Omni_Localizer",
        "Omni_Pre_Processor",
        "Omni_Re_Formatter",
    )
    # 本机免费桥（等价于主人机器上的一个「现成模型端点」）。用 OPENAI_* 是因为
    # AutoInfo 的阶梯第 1 级认的就是这组协议标准变量名；OMNI_AGENT_LLM_* 它不认（已开单）。
    openai_seam = {
        "OPENAI_BASE_URL": "http://127.0.0.1:8787/v1",
        "OPENAI_API_KEY": "local-free-bridge",
        "OPENAI_MODEL": "deepseek-v4.1-flash",
    }
    ai_bin, ai_py = bin_of(ai, "autoinfo"), py_of(ai)
    am_bin = bin_of(am, "automedia")
    ol_bin, opp_bin, orf_bin = bin_of(ol, "ol"), bin_of(opp, "opp"), bin_of(orf, "orf")

    return [
        # ── AutoInfo ──────────────────────────────────────────
        Cell(
            "ai-L1",
            "L1",
            ai,
            "装完能自检，缺件给安装令",
            [
                A(
                    "doctor",
                    "cmd",
                    {"argv": [ai_bin, "doctor"], "cwd": repo_path(ai)},
                    "doctor 是本仓自己的自检入口；rc=0 = 装好了",
                ),
                A(
                    "agent-ready",
                    "cmd",
                    {
                        "argv": [ai_py, "scripts/agent_ready.py"],
                        "cwd": repo_path(ai),
                        "must_contain": r"\[OK \] llm",
                        "env": openai_seam,
                    },
                    "agent_ready 是产品对 agent 的开工契约（#884）；给了模型才判得动",
                ),
            ],
        ),
        Cell(
            "ai-L2",
            "L2",
            ai,
            "三类错配各出确定性码 + 模型梯度三态",
            [
                A(
                    "gradient-ok",
                    "cmd",
                    {
                        "argv": [ai_py, "scripts/agent_ready.py"],
                        "cwd": repo_path(ai),
                        "must_contain": r"ladder step 1",
                        "env": openai_seam,
                    },
                    "梯度第 1 级（harness 注入）能被识别",
                ),
                A(
                    "gradient-blocked",
                    "cmd",
                    {
                        "argv": [ai_py, "scripts/agent_ready.py"],
                        "cwd": repo_path(ai),
                        "expect_rc": 2,
                        "must_contain": r"blocked:no-llm-key",
                        "env_unset": list(openai_seam) + ["AUTOINFO_LLM_API_KEY"],
                    },
                    "没有模型时必须给 blocked:no-llm-key + 修法，不许瞎跑",
                ),
                A(
                    "verdict-line",
                    "cmd",
                    {
                        "argv": [ai_bin, "doctor"],
                        "cwd": repo_path(ai),
                        "must_contain": r"(?im)^\s*(doctor:)?\s*(ready|degraded|blocked|ok\b|结论)",
                    },
                    "逐项输出必须收在一个总判决上（AutoInfo#1084：18 个 ❌ 仍 rc=0）",
                ),
                A(
                    "dead-endpoint-detected",
                    "cmd",
                    {
                        # 错 base_url：必须判成 blocked + 点名 llm，且有 probe 预算
                        # （实测 107s 返回，不是无限挂）。
                        "argv": [ai_bin, "doctor", "--json", "--probe-llm"],
                        "cwd": _ai_probe_dir("dead"),
                        "env_isolate": True,
                        "expect_rc": 1,
                        "must_contain": r'"verdict"\s*:\s*"blocked"',
                        "must_not_contain": r'"verdict"\s*:\s*"ready"',
                    },
                    "死端点要判 blocked 且点名 llm，不许说 ready",
                    timeout=280,
                ),
                A(
                    "missing-key-detected",
                    "cmd",
                    {
                        "argv": [ai_bin, "doctor", "--json", "--probe-llm"],
                        "cwd": _ai_probe_dir("nokey"),
                        "env_isolate": True,
                        "expect_rc": 1,
                        "must_contain": r'"verdict"\s*:\s*"blocked"',
                    },
                    "缺 key 要判 blocked，不许静默 downgrade 成 ready",
                    timeout=280,
                ),
            ],
            note="三态：注入 ok / 不注入 blocked:no-llm-key / 错端点（现无探活）",
        ),
        Cell(
            "ai-L3",
            "L3",
            ai,
            "声明面每条 feature 有非交互命令",
            [
                A(
                    "help-surface",
                    "cmd",
                    {"argv": [ai_bin, "--help"], "cwd": repo_path(ai), "must_contain": "Commands"},
                    "子命令清单可读 = agent 能自己发现能做什么",
                ),
                A(
                    "spec-99",
                    "yaml_dim_sum",
                    {
                        "path": repo_path(ai) / "docs/dev/specs/end-user-matrix.yaml",
                        "path_keys": ["report_demand", "dimensions"],
                        "expect_dims": 5,
                        "expect_total": 99,
                    },
                    "spec 的报表需求面 = 5 维 99 项（声明面的分母）",
                ),
                A(
                    "implemented-has-cmd",
                    "cmd",
                    {
                        # 声明面（99 项）→ 命令映射在 AutoInfo 的
                        # docs/dev/specs/end-user-commands.yaml；这条断言真跑每一条
                        # 路由：CLI 走 `autoinfo --json`（一次性项目），MCP 走活体
                        # tools/list + 真实 tools/call。exit_ok=true 才算这一格绿。
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_ai_enduser_commands.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"exit_ok":\s*true',
                    },
                    "99 项声明面逐条跑通非交互路由（CLI --json / MCP 工具），red=0",
                    timeout=900,
                ),
            ],
        ),
        Cell(
            "ai-L4",
            "L4",
            ai,
            "产物可读，fallback 不许冒充 L3",
            [
                A(
                    "real-run",
                    "cmd",
                    {
                        # 真跑 report:markdown + tutorial:markdown（真 LLM），再打开产物
                        # 判：reached=L3、provenance 无 fallback 标记、产物不是空壳、
                        # 该有的小节标题在场。无 LLM 通道时脚本 exit 127 ⇒ 本格记 ⛔。
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_ai_artifacts.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "真跑 report/tutorial 两条：L3 + 无 fallback + 产物可读（#1076/#1082 修复后）",
                    timeout=1800,
                )
            ],
            # 需要模型真产出 report/tutorial 内容（生成链）⇒ 显式走旧 llm 路。
            engine=ENGINE_PIN_LLM,
        ),
        Cell(
            "ai-L5",
            "L5",
            ai,
            "错误码有处置 + 重入不覆写",
            [
                A(
                    "known-issues",
                    "file",
                    {"path": repo_path(ai) / "docs/dev/KNOWN_ISSUES.md"},
                    "失败处置表存在",
                ),
                A(
                    "no-overwrite-regression",
                    "grep",
                    {
                        "root": repo_path(ai) / "tests",
                        "pattern": r"def test_\w*no_overwrite",
                        "min": 1,
                    },
                    "#1069（配置被覆写）类缺陷要有回归测试兜住",
                ),
            ],
        ),
        Cell(
            "ai-L6",
            "L6",
            ai,
            "升级/回退可实跑，哨兵 0 新红",
            [
                A(
                    "restore-runbook",
                    "grep",
                    {
                        "root": repo_path(ai) / "docs",
                        "glob": "*.md",
                        "pattern": r"validate-restore|rollback|回退",
                        "min": 1,
                    },
                    "回退要有文案，不然 agent 出错只能猜",
                ),
                # 真跑：建「上一个 release tag」+ 当前 checkout 两个 wheel，建新 venv
                # 装旧版 → 跑哨兵（doctor / domain list / status / --help，空 HOME）
                # → `uv pip install -U` 升到当前版 → 同一套哨兵再跑 → 0 新红
                # → 回退装回旧版 → 哨兵绿集合必须与升级前一致。
                # 旧断言是 todo（"要跑升级前后两轮哨兵；S5 造"）。
                A(
                    "sentinel-diff",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_ai_upgrade_sentinel.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "上一 release tag → 当前 checkout：升级 0 新红、回退可实跑",
                    timeout=1800,
                )
            ],
        ),
        # ── AutoMedia ─────────────────────────────────────────
        Cell(
            "am-L1",
            "L1",
            am,
            "装完能自检",
            [
                A(
                    "version",
                    "cmd",
                    {"argv": [am_bin, "--version"], "cwd": repo_path(am)},
                    "二进制能跑",
                ),
                A(
                    "doctor",
                    "cmd",
                    {"argv": [am_bin, "doctor"], "cwd": repo_path(am)},
                    "本仓自检 rc=0（含外部服务探测，慢）",
                    timeout=240,
                ),
            ],
        ),
        Cell(
            "am-L2",
            "L2",
            am,
            "凭据/OL_CONFIG/.env 三类出码",
            [
                A(
                    "cred-doc",
                    "file",
                    {
                        "path": repo_path(am) / "docs/user/platform-capability-matrix.md",
                        "must_contain": "(?i)credential|凭据",
                    },
                    "凭据缺的边界有书面声明",
                ),
                A(
                    "config-missing-has-code",
                    "cmd",
                    {
                        # 三类错配之一：没有 model config。要给机器可读 code，
                        # 不能只给一坨字符串（AutoMedia#810）。
                        "argv": [am_bin, "--json", "run", "-t", "readiness probe", "-b", "demo"],
                        "cwd": _am_probe_dir(),
                        "env_isolate": True,
                        # 这条只对「用户自选模型」路径成立：agent 引擎不需要 model config，
                        # 缺配置不会出 AUTOMEDIA_CONFIG_MISSING（实测 agent 默认走到流水线）。
                        "env": {"AUTOMEDIA_LLM_ENGINE": "llm"},
                        "expect_rc": 1,
                        "must_contain": r"AUTOMEDIA_CONFIG_MISSING",
                    },
                    "缺配置要给 code（不是只有 error 字符串）（AutoMedia#810）",
                ),
                A(
                    "unknown-platform-fast-fail",
                    "cmd",
                    {
                        # 三类错配之二：平台名拼错。必须秒级拒绝，
                        # 不许进流水线跑到超时（AutoMedia#809）。
                        "argv": [
                            am_bin, "--json", "run", "-t", "readiness probe",
                            "-b", "demo", "-p", "nosuchplatform",
                        ],
                        "cwd": _am_probe_dir(),
                        "env_isolate": True,
                        "expect_rc": 2,
                        "must_contain": r"AUTOMEDIA_UNKNOWN_PLATFORM",
                    },
                    "未知平台要秒级拒绝并给 code（AutoMedia#809）",
                    timeout=90,
                ),
                A(
                    "usage-error-envelope",
                    "cmd",
                    {
                        # 三类错配之三：参数层错误。--json 下也要信封（AutoMedia#810）。
                        "argv": [am_bin, "--json", "run", "--nosuchflag"],
                        "cwd": _am_probe_dir(),
                        "env_isolate": True,
                        "expect_rc": 2,
                        "must_contain": r"AUTOMEDIA_USAGE_ERROR",
                    },
                    "--json 下参数错误也要信封（AutoMedia#810）",
                ),
                A(
                    "version-ok",
                    "cmd",
                    {
                        # 对照组：证明这个 runner 本身跑得通、不是「怎么跑都红」。
                        # 用 --version（不依赖配置/凭据，任何机器上应恒 0）。
                        "argv": [am_bin, "--version"],
                        "cwd": _am_probe_dir(),
                        "env_isolate": True,
                        "expect_rc": 0,
                        "must_contain": r"\d+\.\d+\.\d+",
                    },
                    "对照组：--version 恒 rc=0 且给版本号",
                ),
            ],
        ),
        Cell(
            "am-L3",
            "L3",
            am,
            "169 场景有命令（12 平台格除外）",
            [
                A(
                    "scenario-registry",
                    "cmd",
                    {
                        # 170 场景 / 363 步：产品 loader 全量加载 → 每步非交互面
                        # 解析（automedia 子命令链 / MCP 工具名 / script）→
                        # 实跑 cli 分类。ok=true 才算这一格绿。
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_am_scenarios.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "170 场景 363 步全部有非交互路由，cli 分类实跑 failed=0",
                    timeout=600,
                ),
                A(
                    "platform-declared",
                    "file",
                    {
                        "path": repo_path(am) / "docs/user/platform-capability-matrix.md",
                        "must_contain": "(?i)recurrence|复发|out of scope|不属|永久",
                    },
                    "12 平台格「不属 demo 范围」必须书面上有复发判据",
                ),
            ],
        ),
        Cell(
            "am-L4",
            "L4",
            am,
            "G0/事实核查已退役（冻结面 #7），不再由代码裁决",
            [
                A(
                    "g0-retired-doc",
                    "grep",
                    {
                        "root": repo_path(am) / "docs/rules",
                        "glob": "*.md",
                        "pattern": "事实核验（原 G0）",
                        "min": 1,
                    },
                    "G0/事实核验退役须在发布契约书面上登记（AutoMedia#868）",
                ),
                A(
                    "fact-check",
                    "absent_file",
                    {"path": repo_path(am) / "src/automedia/gates/fact_check.py"},
                    "事实核查门文件已随 AutoMedia#868 删除，不应再存在",
                ),
            ],
        ),
        Cell(
            "am-L5",
            "L5",
            am,
            "失败不留半成品",
            [
                # 真跑：`automedia demo --mode bogus_mode` 让流水线失败，然后打开
                # 它的 home 目录看有没有留下「完成」痕迹（exit code / Demo complete
                # 文案 / DEMO.md 标记），再用有效 mode 做对照组。旧断言是 todo ——
                # AutoMedia tests/ 里没有可指名的「失败不留半成品」用例；2026-12-15
                # 真跑暴露：失败 run 仍 exit 0 + 打 Demo complete + 在 projects 根
                # 写 DEMO.md（AutoMedia#813，已修）。
                A(
                    "partial-artifact-guard",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_am_partial_artifact.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "失败 run 必须 fail-closed（非零退出、无完成标记），成功 run 对照组必须仍绿",
                    timeout=900,
                )
            ],
        ),
        Cell(
            "am-L6",
            "L6",
            am,
            "平台矩阵 Recurrence 可执行",
            [
                A(
                    "matrix-recurrence",
                    "grep",
                    {
                        "root": repo_path(am) / "docs",
                        "glob": "*.md",
                        "pattern": r"(?i)recurrence",
                        "min": 1,
                    },
                    "声明要有复发判据才算声明，不是一句「不做」",
                )
            ],
        ),
        # ── Omni_Localizer ────────────────────────────────────
        Cell(
            "ol-L1",
            "L1",
            ol,
            "装完能自检（5 项）+ 活体探针",
            [
                A(
                    "doctor",
                    "cmd",
                    {"argv": [ol_bin, "doctor"], "cwd": repo_path(ol)},
                    "ol doctor 是官方自检入口（5 项）",
                ),
                A(
                    "ping",
                    "cmd",
                    {
                        "argv": [ol_bin, "ping"],
                        "cwd": repo_path(ol),
                        "must_contain": '"status": "ok"',
                    },
                    "ping 返回结构化健康态 = 模块真活着",
                ),
            ],
        ),
        Cell(
            "ol-L2",
            "L2",
            ol,
            "401/429/超时三分支有修法",
            [
                A(
                    "cred-failures-doc",
                    "file",
                    {
                        "path": repo_path(ol) / "docs/dev/credential-failures.md",
                        "must_contain": r"401",
                    },
                    "401 分支有书面处置",
                ),
                A(
                    "doctor-detects-missing-key",
                    "cmd",
                    {
                        # 不能在仓里验「零凭据」：OL 会从包根加载 .env，
                        # 仓根那份 .env 有真 key，会把现场抹掉（实测：env -i 也没用）。
                        # 改成确定性变体：拿一份 config 副本，把 api_key 全换成
                        # 一个**保证不存在**的变量 ⇒ 未解析必然发生，与环境无关。
                        "argv": [ol_bin, "doctor", "--config", str(_ol_probe_config())],
                        "cwd": _neutral_cwd(),
                        "expect_rc": 1,
                        "must_contain": r"OL_PROBE_UNSET_[A-Z]+",
                        "env_isolate": True,
                        "env_unset": [
                            "ZHIPU_API_KEY",
                            "OPENAI_API_KEY",
                            "OPENAI_BASE_URL",
                            "OMNI_AGENT_LLM_API_KEY",
                        ],
                    },
                    "没 key 时 doctor 必须 FAIL —— 否则 5/5 PASS 是假绿（OL#243）",
                ),
                A(
                    "429-timeout",
                    "grep",
                    {
                        "root": repo_path(ol) / "docs",
                        "glob": "*.md",
                        "pattern": r"429|rate.?limit|timeout|超时",
                        "min": 3,
                    },
                    "429/超时也要有处置行",
                ),
            ],
        ),
        Cell(
            "ol-L3",
            "L3",
            ol,
            "translate-md / translate-xliff 16 格式有命令",
            [
                A(
                    "translate-md",
                    "cmd",
                    {"argv": [ol_bin, "translate-md", "--help"], "cwd": repo_path(ol)},
                    "md 路径入口存在",
                ),
                A(
                    "translate-xliff",
                    "cmd",
                    {"argv": [ol_bin, "translate-xliff", "--help"], "cwd": repo_path(ol)},
                    "xliff 路径入口存在",
                ),
                # 真跑：把夹具 md 真翻一遍，再把译文与原文逐项对照（结构/行内标记/
                # 机器 token/是否真翻了）。只查 `--help` 只能证明入口没被删，
                # 证明不了这条路径可用 —— 2026-12-14 就是在这个缺口里发现时间码
                # 被翻成全角（Omni_Localizer#286）。
                A(
                    "translate-md-real-run",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_ol_translate.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "真跑 en→zh，产物结构/标记/时间码逐项对照",
                    timeout=900,
                ),
            ],
            # 需要模型真翻译出译文（生成链）⇒ 显式走旧 llm 路。
            engine=ENGINE_PIN_LLM,
        ),
        Cell(
            "ol-L4",
            "L4",
            ol,
            "术语/时间码/markup 不被破坏",
            [
                A(
                    "shield-tests",
                    "grep",
                    {
                        "root": repo_path(ol) / "tests",
                        "pattern": r"<!--|timecode|srt|term.?glossary",
                        "min": 3,
                    },
                    "#274（时间码）/ #284（HTML 注释）这类标记保护要有测试",
                )
            ],
        ),
        Cell(
            "ol-L5",
            "L5",
            ol,
            "fail-closed 不删源 + 并发缓存不产 0 字节",
            [
                A(
                    "cache-race-regression",
                    "grep",
                    {
                        "root": repo_path(ol) / "tests",
                        "pattern": r"283|cache_race|empty_translation",
                        "min": 1,
                    },
                    "OL#283（并发缓存 0 字节）修了必须有回归测试，否则还会复发",
                )
            ],
        ),
        Cell(
            "ol-L6",
            "L6",
            ol,
            "版本 pin + mcp 2.x 迁移",
            [
                A(
                    "mcp-migration",
                    "grep",
                    {
                        "root": repo_path(ol) / "docs",
                        "glob": "*.md",
                        "pattern": r"mcp.{0,10}2\.|mcp 2",
                        "min": 1,
                    },
                    "mcp 2.x 迁移要有文案（否则升级必踩）",
                )
            ],
        ),
        # ── Omni_Pre_Processor ────────────────────────────────
        Cell(
            "opp-L1",
            "L1",
            opp,
            "装完能自检（本格当前应为红）",
            [
                A(
                    "doctor",
                    "cmd",
                    {"argv": [opp_bin, "doctor"], "cwd": repo_path(opp)},
                    "S1 的活：opp 现在没有 doctor（实测 rc=1），要给只读自检",
                ),
                A(
                    "version",
                    "cmd",
                    {"argv": [opp_bin, "--version"], "cwd": repo_path(opp)},
                    "连 --version 都没有（实测 rc=2），CLI 面不统一",
                ),
            ],
        ),
        Cell(
            "opp-L2",
            "L2",
            opp,
            "凭据/目录错配出码",
            [
                A(
                    "config-not-hijacked",
                    "cmd",
                    {
                        "argv": [opp_bin, "doctor"],
                        "cwd": repo_path(orf),
                        # 判据收在「它有没有识破」：rc=1 + 明说这不是 OPP 的 config。
                        # 不再用「输出里不许出现兄弟仓路径」—— 识破时**必须**点名那个路径，
                        # 否则读者不知道它拒的是谁（OPP#205 修好后输出变成
                        # "found …/Omni_Re_Formatter/config/default.yaml but it is not an OPP config"）。
                        "expect_rc": 1,
                        "must_contain": r"not an OPP config",
                    },
                    "从兄弟仓目录跑自检，不许把兄弟仓的 config 报成本仓的（OPP#203）",
                ),
                A(
                    "config-not-found",
                    "cmd",
                    {
                        "argv": [
                            opp_bin, str(_opp_probe_input()), "--target-format", "md",
                            "--config", "/nonexistent/opp-config.yaml", "--json",
                        ],
                        "cwd": _neutral_cwd(),
                        "expect_rc": 2,
                        "must_contain": r"OPP_CONFIG_NOT_FOUND",
                    },
                    "--json 下「config 路径不存在」要给独立 code（OPP#206）",
                ),
                A(
                    "config-invalid",
                    "cmd",
                    {
                        "argv": [
                            opp_bin, str(_opp_probe_input()), "--target-format", "md",
                            "--config", str(_opp_probe_dir() / "bad-config.yaml"), "--json",
                        ],
                        "cwd": _neutral_cwd(),
                        "expect_rc": 2,
                        "must_contain": r"OPP_CONFIG_INVALID",
                    },
                    "--json 下「config 内容非法」要与路径不存在区分（OPP#206）",
                ),
                A(
                    "output-unwritable",
                    "cmd",
                    {
                        "argv": [
                            opp_bin, str(_opp_probe_input()), "--target-format", "md",
                            "--output-dir", _opp_unwritable_dir(), "--json",
                        ],
                        "cwd": _neutral_cwd(),
                        "expect_rc": 1,
                        "must_contain": r"OPP_OUTPUT_UNWRITABLE",
                        "must_not_contain": r"Traceback \(most recent call last\)",
                    },
                    "--json 下「输出目录不可写」要给 code，不许裸 traceback（OPP#206）",
                ),
                A(
                    "happy-extract",
                    "cmd",
                    {
                        # 对照组：证明上面三条不是「怎么跑都红」。
                        "argv": [
                            opp_bin, str(_opp_probe_input()), "--target-format", "md",
                            "--output-dir", str(_opp_probe_dir() / "out"), "--json",
                        ],
                        "cwd": _neutral_cwd(),
                        "expect_rc": 0,
                        "must_contain": r'"success"\s*:\s*true',
                    },
                    "对照组：合法输入 rc=0 且 --json 报 success=true",
                ),
            ],
        ),
        Cell(
            "opp-L3",
            "L3",
            opp,
            "extract 全格式有命令",
            [
                A(
                    "help",
                    "cmd",
                    {"argv": [opp_bin, "--help"], "cwd": repo_path(opp)},
                    "CLI 面可读",
                ),
                A(
                    "extract",
                    "cmd",
                    {"argv": [opp_bin, "extract", "--help"], "cwd": repo_path(opp)},
                    "抽取入口存在",
                ),
                # 真跑：现场造一份 docx（标题 + 行内代码 + 链接 + 2×2 表格），真抽成 md，
                # 再对**产物**逐项对照。抽取类产品的失败模式是**静默降级**（docling 不可用
                # 退到 readability），退出码照样 0 —— `--help` 对此一无所知。
                A(
                    "extract-docx-real-run",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_opp_extract.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "真跑 docx→md，标题/表格/行内代码/可追溯逐项对照",
                    timeout=700,
                ),
            ],
        ),
        Cell(
            "opp-L4",
            "L4",
            opp,
            "抽取质量按可测指标",
            [
                A(
                    "metrics-tests",
                    "file",
                    {"path": repo_path(opp) / "tests/mcp/test_opp_metrics.py"},
                    "指标要有专门测试文件，不然「质量」是形容词",
                )
            ],
        ),
        Cell(
            "opp-L5",
            "L5",
            opp,
            "静默失败给确定性错误",
            [
                A(
                    "error-envelope",
                    "file",
                    {"path": repo_path(opp) / "tests/test_t07_error_envelope.py"},
                    "#190 类静默失败要靠错误信封测试兜住",
                ),
                A(
                    "error-handler",
                    "file",
                    {"path": repo_path(opp) / "tests/test_error_handler.py"},
                    "错误处理器有单测",
                ),
            ],
        ),
        Cell(
            "opp-L6",
            "L6",
            opp,
            "wheel 自带 config + pin 升级 0 新红",
            [
                # 真跑：建 wheel → 打开 zip 看有没有 opp/config/default.yaml →
                # 解包到临时目录、cwd 指向仓外、无 OPP_CONFIG_PATH 时 OPPConfig()
                # 能定位到包内副本；再加对照组（显式 OPP_CONFIG_PATH 仍优先）。
                # 原来这里是 grep `package-data|package_data` in *.toml —— 那是
                # setuptools 的词，OPP 是 hatchling（force-include），关键字永远
                # 对不上；而且关键字命中也不证明 wheel 里真有那份 yaml（OPP#200）。
                A(
                    "wheel-config",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_opp_wheel_config.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "建 wheel 实查 opp/config/default.yaml 在 zip 里，且仓外 cwd 能解析到它（#200）",
                    timeout=900,
                )
            ],
        ),
        # ── Omni_Re_Formatter ─────────────────────────────────
        Cell(
            "orf-L1",
            "L1",
            orf,
            "装完能自检（本格当前应为红）",
            [
                A(
                    "doctor",
                    "cmd",
                    {"argv": [orf_bin, "doctor"], "cwd": repo_path(orf)},
                    "S1 的活：orf doctor 实测 No such command",
                ),
                A(
                    "version",
                    "cmd",
                    {"argv": [orf_bin, "--version"], "cwd": repo_path(orf)},
                    "orf --version 有（对照组：说明只是缺 doctor）",
                ),
            ],
        ),
        Cell(
            "orf-L2",
            "L2",
            orf,
            "错误码分支有修法",
            [
                A(
                    "usage-error-json",
                    "cmd",
                    {
                        # 输入文件不存在：agent 必须能读出「这是哪一类错」。
                        # 契约见 docs/rules/conversion-contract.md R3（--json 必须给
                        # {"success": false, "errors": [{code, message}]}）。
                        "argv": [orf_bin, "apply-md", "nope.md", "-t", "docx", "--json"],
                        "cwd": _orf_probe_dir(),
                        "expect_rc": 2,
                        "must_contain": r"USAGE_ERROR",
                    },
                    "--json 下「输入不存在」要给机器可读 code（ORF#156）",
                ),
                A(
                    "bad-format-json",
                    "cmd",
                    {
                        "argv": [orf_bin, "apply-md", "in.md", "-t", "zzz", "--json"],
                        "cwd": _orf_probe_dir(),
                        "expect_rc": 2,
                        "must_contain": r"USAGE_ERROR",
                    },
                    "--json 下「格式拼错」要给机器可读 code（ORF#156）",
                ),
                A(
                    "happy-path-json",
                    "cmd",
                    {
                        # 对照组：证明上面两条不是「怎么跑都红」。
                        "argv": [orf_bin, "apply-md", "in.md", "-t", "docx", "--json"],
                        "cwd": _orf_probe_dir(),
                        "expect_rc": 0,
                        "must_contain": r'"success"\s*:\s*true',
                    },
                    "对照组：合法转换 rc=0 且 --json 报 success=true",
                ),
            ],
        ),
        Cell(
            "orf-L3",
            "L3",
            orf,
            "apply-md / apply-xliff 16 格式有命令",
            [
                A(
                    "apply-md",
                    "cmd",
                    {"argv": [orf_bin, "apply-md", "--help"], "cwd": repo_path(orf)},
                    "md 回填入口存在",
                ),
                A(
                    "apply-xliff",
                    "cmd",
                    {"argv": [orf_bin, "apply-xliff", "--help"], "cwd": repo_path(orf)},
                    "xliff 回填入口存在",
                ),
                # 真跑：现写一份 md（标题 + 行内代码 + 链接 + 2×2 表格）真回填成 docx，
                # 再把 docx **重新打开**逐项对照。回填类产品的失败模式是「产出一个
                # 打不开/内容走样的文件却报成功」—— 判据必须落在产物上。
                A(
                    "apply-md-real-run",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_orf_apply.py"),
                            "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "真跑 md→docx，重开产物判标题/表格/行内/可回读",
                    timeout=700,
                ),
            ],
        ),
        Cell(
            "orf-L4",
            "L4",
            orf,
            "表格/章节结构保住（看 document.xml）",
            [
                A(
                    "docx-table-cells",
                    "file",
                    {"path": repo_path(orf) / "tests/test_xliff2docx_table_cells.py"},
                    "表格必须验单元格结构（纯文本提取看不出丢表）",
                ),
                A(
                    "pptx-table-cells",
                    "file",
                    {"path": repo_path(orf) / "tests/test_xliff2pptx_table_cells.py"},
                    "pptx 表格同样要验",
                ),
            ],
        ),
        Cell(
            "orf-L5",
            "L5",
            orf,
            "失败不留半成品",
            [
                A(
                    "false-success",
                    "file",
                    {"path": repo_path(orf) / "tests/test_apply_md_false_success.py"},
                    "失败必须报错而不是「写了个半成品还说成功」",
                )
            ],
        ),
        Cell(
            "orf-L6",
            "L6",
            orf,
            "版本 + fidelity",
            [
                A(
                    "fidelity",
                    "grep",
                    {"root": repo_path(orf) / "src", "pattern": r"fidelity", "min": 1},
                    "fidelity 是演进面的可复算指标，得真在代码里",
                )
            ],
        ),
        # ── 第七面 X · 跨仓链（owner 12-13 裁定纳入；chain 断言用 fake-LLM）──
        Cell(
            "ch-1",
            "X",
            "跨仓链",
            "OPP extract → OL translate-md：两级产物存在，译文非空",
            [
                A(
                    "opp-to-ol",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_chain.py"),
                            "--cell", "ch-1", "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "一条链 rc=0；OPP 抽出的 md 与 OL 译后 md 都在，译文非空且与源不同",
                    timeout=400,
                )
            ],
        ),
        Cell(
            "ch-2",
            "X",
            "跨仓链",
            "OL 译后 md → ORF apply-md：终产物 docx 结构保住（看 document.xml）",
            [
                A(
                    "ol-to-orf",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_chain.py"),
                            "--cell", "ch-2", "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "重开 docx：可打开、document.xml 有 <w:tbl>（不看纯文本提取）",
                    timeout=400,
                )
            ],
        ),
        Cell(
            "ch-3",
            "X",
            "跨仓链",
            "OPP → OL → ORF 全链：三级中间产物都在且非空；上游失败不许报成功",
            [
                A(
                    "full-chain",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_chain.py"),
                            "--cell", "ch-3", "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "三级产物非空 + 终产物结构 + 坏输入时第一级失败且链不继续",
                    timeout=600,
                )
            ],
        ),
        Cell(
            "ch-4",
            "X",
            "跨仓链",
            "3 格式批走全链 + XLIFF 表格单元格不丢 + 单格失败不拉死后续",
            [
                A(
                    "format-batch",
                    "cmd",
                    {
                        "argv": [
                            sys.executable,
                            str(Path(__file__).resolve().parent / "check_chain.py"),
                            "--cell", "ch-4", "--json",
                        ],
                        "cwd": PROJ,
                        "must_contain": r'"ok":\s*true',
                    },
                    "docx/pptx/html 三条链都过、xliff 回填表格 4 格都在、坏格不影响后续",
                    timeout=900,
                )
            ],
        ),
    ]


# ─────────────────────────── 主流程 ───────────────────────────
def _verify_reasons(states: list[dict]) -> list[str]:
    """读数信封（E2）的 reasons：只判真实仓，伪仓（PSEUDO_REPOS）跳过。

    四个条件任一不满足就产生 reason ⇒ UNVERIFIED（既不判红也不判绿）。
    真实仓的判据不许放宽：仓不在 / 工作树脏 / 拿不到远端 main / sha≠远端 main。
    """
    reasons: list[str] = []
    for st in states:
        if st.get("repo") in PSEUDO_REPOS:
            continue
        if not st.get("present"):
            reasons.append(f"{st['repo']}: 仓不在")
            continue
        if st.get("dirty"):
            reasons.append(f"{st['repo']}: 工作树脏")
        if not st.get("remote_main"):
            reasons.append(f"{st['repo']}: 拿不到远端 main")
        elif not st.get("on_remote_main"):
            reasons.append(
                f"{st['repo']}: 被测 {st.get('sha')} != 远端 main {(st.get('remote_main') or '')[:7]}"
            )
    return reasons


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--face")
    ap.add_argument("--only")
    ap.add_argument(
        "--engine",
        choices=(ENGINE_AGENT, ENGINE_PIN_LLM),
        help="只跑某一形态分组：agent（默认形态，0 key）或 pin-llm（旧 llm 路对照）",
    )
    ap.add_argument("--md")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)

    outdir = (
        Path(args.out_dir)
        if args.out_dir
        else (DEV / "portfolio/agent化整改/demo-readiness" / time.strftime("%Y%m%d-%H%M%S"))
    )
    outdir.mkdir(parents=True, exist_ok=True)

    sel = cells()
    if args.face:
        sel = [c for c in sel if c.face.upper() == args.face.upper()]
    if args.only:
        want = {x.strip() for x in args.only.split(",") if x.strip()}
        sel = [c for c in sel if c.id in want]
    if args.engine:
        sel = [c for c in sel if c.engine == args.engine]
    if not sel:
        print("没有选中任何格", file=sys.stderr)
        return 2

    results = []
    for c in sel:
        cdir = outdir / c.id
        cdir.mkdir(exist_ok=True)
        rows, statuses = [], []
        for a in c.asserts:
            st, detail, ev = eval_assert(a, cdir, c.engine)
            statuses.append(st)
            if ev:
                (cdir / f"{a.label}.txt").write_text(ev, encoding="utf-8")
            rows.append(
                {
                    "assert": a.label,
                    "kind": a.kind,
                    "status": st,
                    "detail": detail,
                    "human": a.human,
                    "evidence": str(cdir / f"{a.label}.txt") if ev else "",
                }
            )
        if "red" in statuses:
            cell_status = "red"
        elif "blocked" in statuses:
            cell_status = "blocked"
        elif "todo" in statuses:
            cell_status = "todo"  # 有断言还缺 ⇒ 判据不完整，不许算绿
        else:
            cell_status = "green"
        results.append(
            {
                "id": c.id,
                "face": c.face,
                "repo": c.repo,
                "title": c.title,
                "status": cell_status,
                "engine": c.engine,
                "declared": c.declared,
                "note": c.note,
                "asserts": rows,
                "evidence_dir": str(cdir),
            }
        )

    counts = {
        k: sum(1 for r in results if r["status"] == k) for k in ("green", "red", "blocked", "todo")
    }
    engine_counts = {}
    for _group in ("agent", "pin_llm"):
        _want = ENGINE_PIN_LLM if _group == "pin_llm" else ENGINE_AGENT
        _rows = [r for r in results if r["engine"] == _want]
        engine_counts[_group] = {
            "cells": len(_rows),
            **{k: sum(1 for r in _rows if r["status"] == k) for k in ("green", "red", "blocked", "todo")},
        }
    measured = sorted({c["repo"] for c in results})
    states = [repo_state(r) for r in measured]
    # 读数信封（E2）：四个条件都满足才算 VERIFIED；否则 UNVERIFIED（既不判红也不判绿）
    reasons = _verify_reasons(states)
    iso_tag = os.environ.get("HERMES_ISO_RUN", "")
    if not iso_tag:
        reasons.append("未在隔离副本里跑（缺 HERMES_ISO_RUN；用 readiness_isolated.py）")
    verified = not reasons
    payload = {
        "schema": "demo-readiness/v1",
        "repo_states": states,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "out_dir": str(outdir),
        "cells": results,
        "counts": counts,
        "engine_counts": engine_counts,
        "exit_ok": counts["red"] == 0 and counts["todo"] == 0,
        "envelope": {
            "verified": verified,
            "verdict": "VERIFIED" if verified else "UNVERIFIED",
            "isolated": bool(iso_tag),
            "iso_tag": iso_tag,
            "reasons": reasons,
        },
    }
    (outdir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # markdown
    envline = (
        f"- 读数信封：**{payload['envelope']['verdict']}**"
        + (f"（隔离 {iso_tag}）" if iso_tag else "（未隔离）")
        + ("" if verified else " — " + "；".join(reasons))
    )
    lines = [
        "# demo 可交付 34 格现状",
        "",
        f"- 生成：{payload['generated_at']}",
        f"- 读数：**绿 {counts['green']} / 红 {counts['red']} / ⛔ {counts['blocked']} / 未造断言 {counts['todo']}**",
        "- 形态分组："
        + "；".join(
            f"{name} {ec['cells']} 格（绿 {ec['green']} / 红 {ec['red']} / ⛔ {ec['blocked']} / 未造 {ec['todo']}）"
            for name, ec in engine_counts.items()
        ),
        envline,
        f"- 证据：`{outdir}`",
        "- 被测量仓："
        + "；".join(
            f"`{st['repo']}@{st.get('sha', '?')}{'*' if st.get('dirty') else ''}{'=' if st.get('on_remote_main') else '≠'}`"
            for st in payload["repo_states"]
        ),
        "",
        "| 格 | 面 | 仓 | 形态 | 这一格要证明什么 | 状态 | 读数 |",
        "|:--|:--|:--|:--|:--|:--|:--|",
    ]
    icon = {"green": "✅", "red": "❌", "blocked": "⛔", "todo": "⏳"}
    for r in results:
        detail = "；".join(f"{a['assert']}={a['status']}" for a in r["asserts"])
        lines.append(
            f"| `{r['id']}` | {r['face']} | {r['repo']} | {r['engine']} | {r['title']} | {icon[r['status']]} {r['status']} | {detail} |"
        )
    md = "\n".join(lines) + "\n"
    (outdir / "summary.md").write_text(md, encoding="utf-8")

    if args.md:
        Path(args.md).write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md)
        for r in results:
            if r["status"] in ("red", "blocked"):
                for a in r["asserts"]:
                    if a["status"] in ("red", "blocked"):
                        print(f"  [{r['id']}] {a['assert']}: {a['detail']}")
    # 0 = 格子绿且信封 VERIFIED；1 = 有红/未造；3 = 格子绿但 UNVERIFIED
    if not payload["exit_ok"]:
        return 1
    return 0 if verified else 3


if __name__ == "__main__":
    sys.exit(main())
