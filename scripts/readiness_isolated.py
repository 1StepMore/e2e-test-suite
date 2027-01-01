#!/usr/bin/env python3
"""Isolated runner for ``demo_readiness.py`` (e2e-test-suite #583).

Copies the five product repos (plus this suite's scripts) into a fresh temp
workspace ``<root>/01-Projects/``, sets ``HERMES_WORKSPACE=<root>`` and
``HERMES_ISO_RUN=<tag>``, then runs the copied ``scripts/demo_readiness.py``
with the same Python interpreter. Finally prints the readout envelope verdict
and cell counts from ``<out>/summary.json``; exits 0 only when
``envelope.verified`` is true and ``counts.red == 0``.

Isolation strategy and trade-offs:
- Repos are materialised as detached ``git worktree`` checkouts of the source
  HEAD commit (the module repos are partial/promisor clones, so a local clone
  fails). This keeps ``.git`` so the envelope's ``repo_state`` can read
  HEAD / remote main, never copies untracked files (``.env``, caches, build
  output) and never mutates the source working tree. Trade-off: only committed
  state is measured — uncommitted working-tree edits are not copied — and git
  registers the temporary worktrees under the source repo's ``.git/worktrees``
  (run with ``--cleanup`` to remove them).
- Virtualenvs are NOT copied (each is hundreds of MB to several GB). Instead
  each copy gets a directory junction/symlink (``.venv_win`` / ``.venv`` /
  ``.venv_ol``) pointing at the original repo's venv, because the cells invoke
  ``<repo>/.venv_win/Scripts/*.exe`` and Windows entry-point launchers embed
  absolute interpreter paths anyway. Trade-off: isolation covers the working
  tree, cwd and untracked files, not the installed package code — the venv's
  editable install still executes the original source tree.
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
import time
from pathlib import Path

FIXTURE_CONFIG = Path(__file__).resolve().parent / "fixtures" / "autoinfo-llm.fixture.yaml"
FIXTURE_PROJECT_CONFIG = (
    Path(__file__).resolve().parent / "fixtures" / "autoinfo-project.fixture.yaml"
)
FIXTURE_KB = Path(__file__).resolve().parent / "fixtures" / "autoinfo-kb"
FIXTURE_API_KEY = "fixture-not-a-secret"
FIXTURE_DATE_TOKEN = "__FIXTURE_DATE__"
_ENV_DEFAULT_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

DEFAULT_REPOS = [
    "AutoInfo",
    "AutoMedia-repo",
    "Omni_Localizer",
    "Omni_Pre_Processor",
    "Omni_Re_Formatter",
]
WORKSPACE_FALLBACK = Path("/mnt/d/Hermes-Workspace")
SUITE_NAME = "e2e-test-suite"
VENV_DIRS = (".venv_win", ".venv", ".venv_ol", ".venv_py313")

_SUITE_IGNORE = {
    ".git",
    ".venv",
    ".venv_win",
    ".venv_ol",
    ".venv_py313",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    ".coding-agent.lock.d",
    ".iso-smoke-root",
    ".pytest-iso-tmp",
    ".env",
    "logs",
    "validation-runs",
    "test_artifacts",
    "test-artifacts",
    "test-output",
}


def default_source_workspace(script_file: Path | str | None = None) -> Path:
    """Resolve the workspace that holds ``01-Projects/`` (Windows-safe)."""
    env = os.environ.get("HERMES_WORKSPACE")
    if env:
        return Path(env)
    here = Path(script_file) if script_file is not None else Path(__file__)
    derived = here.resolve().parents[3]
    if (derived / "01-Projects").is_dir():
        return derived
    return WORKSPACE_FALLBACK


def envelope_ok(payload: dict) -> bool:
    """Exit-0 gate: envelope VERIFIED and zero red cells."""
    envelope = payload.get("envelope") or {}
    counts = payload.get("counts") or {}
    return bool(envelope.get("verified")) and int(counts.get("red", 0)) == 0


def render_fixture(text: str, env: dict[str, str] | None = None) -> str:
    """Expand ``${VAR:-default}`` placeholders in the fixture template."""
    source = os.environ if env is None else env

    def _repl(match: re.Match) -> str:
        var, default = match.group(1), match.group(2) or ""
        val = source.get(var)
        return val if val else default

    return _ENV_DEFAULT_REF.sub(_repl, text)


def prepare_isolated_home(root: Path) -> Path:
    """Create the isolated HOME and seed AutoInfo's fixture config if absent."""
    home = root / "home"
    cfg = home / ".autoinfo" / "config.yaml"
    if not cfg.is_file():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        template = FIXTURE_CONFIG.read_text(encoding="utf-8")
        cfg.write_text(render_fixture(template), encoding="utf-8")
    return home


def prepare_ai_project_config(proj: Path) -> Path | None:
    """Seed AutoInfo's repo-local config from the fixture unless one exists."""
    repo = proj / "AutoInfo"
    if not repo.is_dir():
        return None
    cfg = repo / ".autoinfo" / "config.yaml"
    if not cfg.is_file():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(FIXTURE_PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    return cfg


def seed_ai_kb(proj: Path, day: str | None = None) -> int:
    """Copy the repo-owned KB fixture into the isolated AutoInfo knowledge tree."""
    repo = proj / "AutoInfo"
    if not repo.is_dir() or not FIXTURE_KB.is_dir():
        return 0
    today = day or time.strftime("%Y-%m-%d")
    dst_root = repo / "knowledge"
    written = 0
    for src in sorted(FIXTURE_KB.rglob("*.md")):
        dst = dst_root / src.relative_to(FIXTURE_KB)
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        body = src.read_text(encoding="utf-8").replace(FIXTURE_DATE_TOKEN, today)
        dst.write_text(body, encoding="utf-8")
        written += 1
    return written


def _apply_isolated_home(env: dict[str, str], home: Path) -> dict[str, str]:
    env["HOME"] = str(home)
    if os.name == "nt":
        env["USERPROFILE"] = str(home)
        tmp = home / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = str(tmp)
        env["TMP"] = str(tmp)
    return env


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return (r.stdout or "").strip()


def _worktree_add(src: Path, dst: Path) -> None:
    """Detached worktree of src's HEAD in dst (no untracked files copied)."""
    head = _git(src, "rev-parse", "HEAD")
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(src), "worktree", "add", "--detach", "--quiet", str(dst), head],
        check=True,
        capture_output=True,
    )


def _link_venvs(src_repo: Path, dst_repo: Path) -> list[str]:
    """Junction/symlink each existing venv dir from the copy to the source."""
    linked: list[str] = []
    for name in VENV_DIRS:
        src = src_repo / name
        dst = dst_repo / name
        if not src.exists() or dst.exists():
            continue
        try:
            if os.name == "nt":
                try:
                    import _winapi  # noqa: PLC0415

                    _winapi.CreateJunction(str(src), str(dst))
                except Exception:
                    subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                        check=True,
                        capture_output=True,
                    )
            else:
                os.symlink(src, dst, target_is_directory=True)
            linked.append(name)
        except Exception as exc:  # noqa: BLE001
            print(f"[iso] WARN: could not link {dst} -> {src}: {exc}", file=sys.stderr)
    return linked


def _unlink_venv_links(dst_repo: Path) -> None:
    """Remove copied venv junctions without touching the linked originals."""
    for name in VENV_DIRS:
        dst = dst_repo / name
        if not (dst.exists() or dst.is_symlink()):
            continue
        try:
            if hasattr(os.path, "isjunction") and os.path.isjunction(dst):
                os.rmdir(dst)  # removes the junction itself, not its target
            elif dst.is_symlink():
                dst.unlink()
        except OSError as exc:  # noqa: BLE001
            print(f"[iso] WARN: could not unlink {dst}: {exc}", file=sys.stderr)


def _copy_suite(src_suite: Path, dst_suite: Path) -> None:
    src_resolved = src_suite.resolve()
    dst_resolved = dst_suite.resolve()
    if dst_resolved == src_resolved:
        raise SystemExit(f"refusing to copy the suite into itself: {dst_suite}")
    # If --root sits inside the suite (e.g. a smoke root), skip the top-level
    # directory that contains the destination so copytree cannot recurse into
    # itself.
    nested_top = None
    if dst_resolved.is_relative_to(src_resolved):
        nested_top = dst_resolved.relative_to(src_resolved).parts[0]

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored = {
            n for n in names if n in _SUITE_IGNORE or n.startswith(".venv")
        }
        if nested_top and Path(dirpath).resolve() == src_resolved:
            ignored.add(nested_top)
        if Path(dirpath).name == SUITE_NAME:
            ignored |= {n for n in names if n.startswith("tmp-")}
        return ignored

    shutil.copytree(src_suite, dst_suite, ignore=_ignore)


# git-ignored environment files a worktree copy does not get but the cells need
# (.autoinfo is seeded from repo fixtures instead: the local copy carries keys)
_ENV_CARRY = (".env", ".env.local", ".automedia")


def _carry_env_files(src: Path, dst: Path) -> None:
    """Copy the git-ignored env/config artefacts (worktree has tracked files only)."""
    for name in _ENV_CARRY:
        s = src / name
        d = dst / name
        if not s.exists() or d.exists():
            continue
        try:
            if s.is_dir():
                shutil.copytree(s, d, symlinks=True)
            else:
                shutil.copy2(s, d)
        except OSError as exc:
            print(f"[iso] warn: could not carry {name} from {src.name}: {exc}", file=sys.stderr)


def build_isolated_root(src_ws: Path, root: Path, repos: list[str]) -> Path:
    proj = root / "01-Projects"
    proj.mkdir(parents=True, exist_ok=True)
    src_proj = src_ws / "01-Projects"
    for name in repos:
        src = src_proj / name
        if not (src / ".git").exists():
            raise SystemExit(f"repo not found or not a git checkout: {src}")
        dst = proj / name
        _worktree_add(src, dst)
        _carry_env_files(src, dst)
        _link_venvs(src, dst)
    src_suite = Path(__file__).resolve().parents[1]
    dst_suite = proj / SUITE_NAME
    _copy_suite(src_suite, dst_suite)
    _link_venvs(src_suite, dst_suite)
    return proj


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run demo_readiness.py in an isolated copy")
    ap.add_argument("--repos", nargs="+", default=DEFAULT_REPOS)
    ap.add_argument("--root", default="")
    ap.add_argument("--workspace", default="")
    ap.add_argument("--tag", default="")
    ap.add_argument("--only", default="", help="forwarded to demo_readiness.py --only")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--cleanup", action="store_true")
    args = ap.parse_args(argv)

    src_ws = Path(args.workspace) if args.workspace else default_source_workspace()
    if not (src_ws / "01-Projects").is_dir():
        print(f"[iso] source workspace has no 01-Projects: {src_ws}", file=sys.stderr)
        return 2

    ts = time.strftime("%Y%m%d-%H%M%S")
    tag = args.tag or f"iso-{ts}"
    if args.root:
        root = Path(args.root).resolve()
        root.mkdir(parents=True, exist_ok=True)
    else:
        root = Path(tempfile.mkdtemp(prefix=f"hermes-{tag}-")).resolve()

    proj = build_isolated_root(src_ws, root, args.repos)
    suite = proj / SUITE_NAME
    demo = suite / "scripts" / "demo_readiness.py"
    if not demo.is_file():
        print(f"[iso] copied suite has no demo_readiness.py: {demo}", file=sys.stderr)
        return 2

    outdir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else root / "00-Records/dev-assets/portfolio/agent化整改/demo-readiness" / ts
    )
    outdir.mkdir(parents=True, exist_ok=True)

    home = prepare_isolated_home(root)
    prepare_ai_project_config(proj)
    kb_seeded = seed_ai_kb(proj)
    env = dict(os.environ)
    _apply_isolated_home(env, home)
    env["AUTOINFO_LLM_API_KEY"] = FIXTURE_API_KEY
    env["HERMES_ISO_RUN"] = tag
    env["HERMES_WORKSPACE"] = str(root)
    # check_* helpers prefer E2E_WORKSPACE over HERMES_WORKSPACE; point them at
    # the isolated 01-Projects so none of the cells leak back to the source tree.
    env["E2E_WORKSPACE"] = str(proj)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # make each repo's venv console scripts (whisper/edge-tts/uv/...) visible
    bins = [str(proj / n / ".venv_win" / "Scripts") for n in args.repos]
    bins.append(str(proj / SUITE_NAME / ".venv_win" / "Scripts"))
    env["PATH"] = os.pathsep.join(bins + [env.get("PATH", "")])

    print(f"[iso] root={root}")
    print(f"[iso] tag={tag}")
    print(f"[iso] out={outdir}")
    print(f"[iso] kb_fixture_files={kb_seeded}")
    demo_args = [sys.executable, str(demo), "--out-dir", str(outdir)]
    if args.only:
        demo_args += ["--only", args.only]
    proc = subprocess.run(
        demo_args,
        cwd=str(proj),
        env=env,
    )
    summary_path = outdir / "summary.json"
    if not summary_path.is_file():
        print(f"[iso] missing summary: {summary_path}", file=sys.stderr)
        return 1
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    envelope = payload.get("envelope") or {}
    counts = payload.get("counts") or {}
    print(
        f"[iso] envelope={envelope.get('verdict')} verified={envelope.get('verified')} "
        f"green={counts.get('green')} red={counts.get('red')} "
        f"blocked={counts.get('blocked')} todo={counts.get('todo')}"
    )
    reasons = envelope.get("reasons") or []
    if reasons:
        print("[iso] reasons: " + "; ".join(str(x) for x in reasons))
    print(f"[iso] demo_readiness rc={proc.returncode}")
    print(f"[iso] summary={summary_path}")
    rc = 0 if envelope_ok(payload) else 1
    if args.cleanup:
        for name in args.repos:
            src = src_ws / "01-Projects" / name
            dst = proj / name
            if dst.exists():
                _unlink_venv_links(dst)
                subprocess.run(
                    ["git", "-C", str(src), "worktree", "remove", "--force", str(dst)],
                    capture_output=True,
                )
        _unlink_venv_links(proj / SUITE_NAME)
        shutil.rmtree(root, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
