"""T-05 regression: omni-suite CLI behavior bugs (narrow scope).

Gap register T-05 (``.omo/plans/agent-oriented-gap-register.md`` §4.1) fixes
three agent-facing CLI defects:

1. ``--fake-llm`` must satisfy the LLM env gate — before the fix only
   ``--dry-run``/``--gates-only`` were recognised, so
   ``omni-suite pipeline x --fake-llm`` exited 1 with no provider keys.
2. ``--versions`` must report the versions the suite actually consumes. Since
   suite#502 the members are installed PyPI releases (pinned in the suite
   ``pyproject.toml``), so the data source is installed distribution metadata;
   the suite itself still comes from the repo ``VERSION`` file.
3. The missing-key warning must go to **stderr** (agents parse stdout).

Pipeline execution is deliberately NOT exercised here — the unit test drives
``cli._no_llm_needed`` directly and the integration tests are fast CLI
invocations (``--versions`` / ``--help``).
"""
from __future__ import annotations

import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path

SUITE_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = SUITE_ROOT / "tests" / "production" / "small_fixture.docx"
VERSION_FILE = SUITE_ROOT / "VERSION"

_LLM_KEYS = ("AMD_API_KEY", "ZHIPU_API_KEY", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")

_MODULE_DISTS = {
    "opp": "omni-pre-processor",
    "ol": "omni-localizer",
    "orf": "omni-re-formatter",
}


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "omni_suite", *args],
        capture_output=True,
        text=True,
        cwd=str(SUITE_ROOT),
        env=env,
        timeout=60,
    )


def _env_without_llm_keys() -> dict[str, str]:
    env = {**os.environ}
    for key in _LLM_KEYS:
        env.pop(key, None)
    env.pop("OMNI_TEST_FAKE_LLM", None)
    return env


def _installed_version(distribution: str) -> str:
    return metadata.version(distribution)


def _version_file_value() -> str:
    for line in VERSION_FILE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    raise AssertionError("VERSION file has no value line")


class TestNoLlmNeeded:
    """The gate decision itself — the deliverable's failing-first unit test."""

    def test_fake_llm_means_no_llm_needed(self, monkeypatch):
        from omni_suite import cli

        # #547: OMNI_TEST_FAKE_LLM is the same seam as --fake-llm, so CI sets it
        # globally; drop it so this test proves the flag alone satisfies the gate.
        monkeypatch.delenv("OMNI_TEST_FAKE_LLM", raising=False)
        assert cli._no_llm_needed([str(FIXTURE), "--fake-llm"]) is True

    def test_dry_run_means_no_llm_needed(self):
        from omni_suite import cli

        assert cli._no_llm_needed([str(FIXTURE), "--dry-run"]) is True

    def test_gates_only_means_no_llm_needed(self, monkeypatch):
        from omni_suite import cli

        # #547: same as above — the env var must not be what makes this pass.
        monkeypatch.delenv("OMNI_TEST_FAKE_LLM", raising=False)
        assert cli._no_llm_needed([str(FIXTURE), "--gates-only"]) is True

    def test_plain_run_needs_llm(self, monkeypatch):
        from omni_suite import cli

        # #547: with no flags a plain run needs an LLM, but the env var is
        # equivalent to --fake-llm, so clear it before asserting the gate.
        monkeypatch.delenv("OMNI_TEST_FAKE_LLM", raising=False)
        assert cli._no_llm_needed([str(FIXTURE)]) is False


class TestVersionsSourceOfTruth:
    """--versions must match the suite VERSION and the consumed member releases.

    The historical test name still says ``pyproject``: the pin lives there,
    but since suite#502 the value actually consumed is the installed release.
    """

    def test_versions_suite_line_matches_version_file(self):
        result = _run("--versions")
        assert result.returncode == 0, result.stderr
        expected = _version_file_value()
        assert f"omni-suite: {expected}" in result.stdout, result.stdout

    def test_versions_module_lines_match_pyproject(self):
        result = _run("--versions")
        assert result.returncode == 0, result.stderr
        for label, dist in _MODULE_DISTS.items():
            expected = _installed_version(dist)
            assert f"{label}: {expected}" in result.stdout, (
                f"expected '{label}: {expected}'\n{result.stdout}"
            )


class TestWarningGoesToStderr:
    """Agents parse stdout; the missing-key warning must not pollute it."""

    def test_help_warning_is_on_stderr_not_stdout(self, tmp_path):
        # #473: the warning fires when no usable channel exists. Point
        # OL_CONFIG_PATH at a profile that declares no roles at all, so the
        # test stays hermetic even on a machine whose Omni_Localizer/.env
        # carries real keys.
        empty_cfg = tmp_path / "no-llm.yaml"
        empty_cfg.write_text("llm_pool: {}\n", encoding="utf-8")
        env = _env_without_llm_keys()
        env["OL_CONFIG_PATH"] = str(empty_cfg)
        result = _run("--help", env=env)
        # #473: the message is capability-based and names no vendor.
        assert "No usable LLM channel" in result.stderr, result.stderr
        assert "No usable LLM channel" not in result.stdout, result.stdout
