"""v9 run_paper --seed-dir: 只铺缺的，不覆盖成员仓已有文件 (#548).

seed/autoinfo/.autoinfo/config.yaml 只写 ``llm:``（domains 故意不写）。
整棵目录覆盖会把成员仓里带 domains 的 config 冲掉，需要 b2b/retail/tech
topic 的格随后全部 blocked-no-topic。
"""

import importlib.util
from pathlib import Path

_RUN_PAPER_PATH = Path(__file__).resolve().parents[2] / "validation" / "v9" / "run_paper.py"
_spec = importlib.util.spec_from_file_location("v9_run_paper", _RUN_PAPER_PATH)
run_paper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_paper)


def test_existing_config_is_kept(tmp_path, capsys):
    seed = tmp_path / "seed"
    repo = tmp_path / "repo"
    (seed / ".autoinfo").mkdir(parents=True)
    (seed / ".autoinfo" / "config.yaml").write_text(
        "llm:\n  provider: openai\n", encoding="utf-8")
    (repo / ".autoinfo").mkdir(parents=True)
    original = "domains:\n  - b2b\n  - retail\n  - tech-ai-developer\n"
    (repo / ".autoinfo" / "config.yaml").write_text(original, encoding="utf-8")

    run_paper.seed_repo(seed, repo)

    out = capsys.readouterr().out
    assert (repo / ".autoinfo" / "config.yaml").read_text(encoding="utf-8") == original
    assert f"[seed] keep existing {repo / '.autoinfo' / 'config.yaml'}" in out
    assert "[seed] copied" not in out


def test_missing_files_are_seeded(tmp_path, capsys):
    seed = tmp_path / "seed"
    repo = tmp_path / "repo"
    (seed / "new" / "nested").mkdir(parents=True)
    (seed / "new" / "nested" / "added.txt").write_text("from seed\n", encoding="utf-8")
    repo.mkdir()

    run_paper.seed_repo(seed, repo)

    out = capsys.readouterr().out
    assert (repo / "new" / "nested" / "added.txt").read_text(encoding="utf-8") == "from seed\n"
    assert f"[seed] copied {seed / 'new' / 'nested' / 'added.txt'} -> {repo / 'new' / 'nested' / 'added.txt'}" in out


def test_seed_recurses_per_file_not_per_directory(tmp_path, capsys):
    """同一目录里已有的文件保留、缺的文件补上（不是整棵目录覆盖）。"""
    seed = tmp_path / "seed"
    repo = tmp_path / "repo"
    (seed / ".autoinfo").mkdir(parents=True)
    (seed / ".autoinfo" / "config.yaml").write_text("llm: {}\n", encoding="utf-8")
    (seed / ".autoinfo" / "extra.yaml").write_text("added: true\n", encoding="utf-8")
    (repo / ".autoinfo").mkdir(parents=True)
    (repo / ".autoinfo" / "config.yaml").write_text("domains:\n  - b2b\n", encoding="utf-8")

    run_paper.seed_repo(seed, repo)

    out = capsys.readouterr().out
    assert (repo / ".autoinfo" / "config.yaml").read_text(encoding="utf-8") == "domains:\n  - b2b\n"
    assert (repo / ".autoinfo" / "extra.yaml").read_text(encoding="utf-8") == "added: true\n"
    assert "[seed] keep existing" in out
    assert "[seed] copied" in out
