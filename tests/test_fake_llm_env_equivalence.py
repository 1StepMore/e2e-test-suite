"""#482: ``--fake-llm`` and ``OMNI_TEST_FAKE_LLM=1`` must be equivalent.

Before the fix the dispatch gate only looked at argv, so on a machine without
an LLM channel an env-only fake run died with ``OMNI_MISSING_LLM_KEYS``, and
the manifest's ``resume_hint`` never carried the fake seam. These tests pin:

a) the env-var equivalence in ``_no_llm_needed`` (plus the no-flag/no-env
   regression),
b) the dispatch gate: env-only fake must not require an LLM channel,
c) a failed OL stage resumed with env-only fake running ``ol`` + ``orf`` to a
   complete manifest.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

from omni_suite import cli, run_manifest

SUITE_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DOCX = SUITE_ROOT / "tests" / "production" / "small_fixture.docx"
# Same root ``omni_suite.cli`` uses for its checkpoints (see r01 tests).
PIPELINE_TMP_ROOT = Path(tempfile.gettempdir()) / "omni-suite-pipeline"
FAKE_ENV = "OMNI_TEST_FAKE_LLM"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _stage_of(cmd: list[str]) -> str:
    """Classify a pipeline subprocess command as opp/ol/orf."""
    if len(cmd) > 1 and cmd[1] == "translate-md":
        return "ol"
    if len(cmd) > 1 and cmd[1] == "apply-md":
        return "orf"
    return "opp"


class FakeRunner:
    """Stand-in for ``subprocess.run`` that fabricates intermediate artifacts."""

    def __init__(self, stem: str, fail_stage: str | None = None) -> None:
        self.stem = stem
        self.fail_stage = fail_stage
        self.kinds: list[str] = []

    def __call__(self, cmd, **kwargs):  # noqa: ANN001 - mirrors subprocess.run
        cmd = [str(c) for c in cmd]
        stage = _stage_of(cmd)
        self.kinds.append(stage)
        if stage == self.fail_stage:
            raise subprocess.CalledProcessError(1, cmd, output="", stderr="boom")
        if stage == "opp":
            out_dir = Path(cmd[cmd.index("--output-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{self.stem}.md").write_text("source md", encoding="utf-8")
        elif stage == "ol":
            out_dir = Path(cmd[cmd.index("-o") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{self.stem}.md").write_text("translated md", encoding="utf-8")
        elif stage == "orf":
            out = Path(cmd[cmd.index("-o") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"PK-fake-docx")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _partial_payload(stdout: str) -> dict:
    """Extract the last JSON object printed on stdout."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"no JSON object on stdout:\n{stdout}")


def _invoke(args: list[str], monkeypatch, runner: FakeRunner) -> int:
    """Run ``cli._run_pipeline`` with subprocess.run patched; return exit code."""
    monkeypatch.setattr(cli.subprocess, "run", runner)
    try:
        cli._run_pipeline(args)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    return 0


@pytest.fixture
def run_id() -> str:
    rid = f"r482-unit-{uuid.uuid4().hex[:10]}"
    yield rid
    shutil.rmtree(PIPELINE_TMP_ROOT / rid, ignore_errors=True)


def _base_args(run_id: str, out: Path, *extra: str) -> list[str]:
    return [
        str(FIXTURE_DOCX),
        "--target-format",
        "docx",
        "--run-id",
        run_id,
        "--output",
        str(out),
        *extra,
    ]


def _manifest(run_id: str) -> dict:
    return json.loads(
        (PIPELINE_TMP_ROOT / run_id / "manifest.json").read_text(encoding="utf-8")
    )


# ---------------------------------------------------------------------------
# a) env var equivalence in the gate predicate
# ---------------------------------------------------------------------------

class TestNoLlmNeeded:
    def test_env_only_fake_is_enough(self, monkeypatch):
        monkeypatch.setenv(FAKE_ENV, "1")
        assert cli._no_llm_needed(["--resume-from", "ol"]) is True

    def test_without_flag_or_env_still_needs_llm(self, monkeypatch):
        monkeypatch.delenv(FAKE_ENV, raising=False)
        assert cli._no_llm_needed(["--resume-from", "ol"]) is False


# ---------------------------------------------------------------------------
# b) dispatch gate: env-only fake must not require an LLM channel
# ---------------------------------------------------------------------------

class TestDispatchGate:
    def test_env_only_fake_is_not_rejected_for_missing_llm(
        self, monkeypatch, capsys
    ):
        monkeypatch.setenv(FAKE_ENV, "1")
        monkeypatch.setattr(
            cli,
            "llm_channel_available",
            lambda *a, **k: (False, "no-usable-llm-model (test)"),
        )
        calls: list[list[str]] = []
        monkeypatch.setattr(
            cli, "_run_pipeline", lambda args: calls.append(args) or {"short": True}
        )

        try:
            content = cli._dispatch(
                ["pipeline", str(FIXTURE_DOCX), "--resume-from", "ol"]
            )
        except SystemExit as exc:
            pytest.fail(
                f"dispatch exited {exc.code} despite {FAKE_ENV}=1 "
                f"(stderr: {capsys.readouterr().err})"
            )

        assert content == {"short": True}
        assert calls == [[str(FIXTURE_DOCX), "--resume-from", "ol"]]


# ---------------------------------------------------------------------------
# c) resume with env-only fake runs to completion
# ---------------------------------------------------------------------------

class TestResumeWithEnvOnlyFake:
    def test_env_only_fake_resume_runs_to_completion(
        self, monkeypatch, capsys, run_id, tmp_path
    ):
        out = tmp_path / "out.docx"
        monkeypatch.delenv(FAKE_ENV, raising=False)
        monkeypatch.setattr(
            cli,
            "llm_channel_available",
            lambda *a, **k: (False, "no-usable-llm-model (test)"),
        )

        # First run: flag selects fake; OL fails, leaving opp intermediates.
        rc = _invoke(
            _base_args(run_id, out, "--fake-llm"),
            monkeypatch,
            FakeRunner(FIXTURE_DOCX.stem, fail_stage="ol"),
        )
        assert rc == 1
        first_manifest = _manifest(run_id)
        assert first_manifest["fake_llm"] is True
        payload = _partial_payload(capsys.readouterr().out)
        assert "--resume-from ol" in payload["resume_hint"]
        assert "--fake-llm" in payload["resume_hint"]

        # Second run: only the env var selects fake, through the real gate.
        monkeypatch.setenv(FAKE_ENV, "1")
        resume_runner = FakeRunner(FIXTURE_DOCX.stem)
        monkeypatch.setattr(cli.subprocess, "run", resume_runner)
        try:
            cli._dispatch(
                [
                    "pipeline",
                    *_base_args(run_id, out, "--resume-from", "ol"),
                ]
            )
        except SystemExit as exc:
            pytest.fail(
                f"resume with {FAKE_ENV}=1 exited {exc.code}: "
                f"{capsys.readouterr().err}"
            )

        assert resume_runner.kinds == ["ol", "orf"], resume_runner.kinds
        resumed_manifest = _manifest(run_id)
        assert resumed_manifest["status"] == "complete"
        assert resumed_manifest["stages"]["opp"]["status"] == "reused"
        assert resumed_manifest["stages"]["ol"]["status"] == "complete"
        assert resumed_manifest["stages"]["orf"]["status"] == "complete"
        assert out.exists()


# ---------------------------------------------------------------------------
# Manifest compatibility: old manifests have no ``fake_llm`` field
# ---------------------------------------------------------------------------

class TestManifestFakeLlmField:
    def test_old_manifest_without_field_loads_as_false(self, tmp_path):
        path = tmp_path / "manifest.json"
        path.write_text(
            json.dumps(
                {
                    "run_id": "old",
                    "input_file": "in.docx",
                    "temp_dir": "/tmp/old",
                    "output": "out.docx",
                    "status": "partial",
                    "failed_stage": "ol",
                }
            ),
            encoding="utf-8",
        )
        manifest = run_manifest.RunManifest.load(path)
        assert manifest.fake_llm is False
        assert "--fake-llm" not in manifest.resume_hint()

    def test_resume_hint_appends_fake_flag(self):
        manifest = run_manifest.RunManifest(
            run_id="r",
            input_file="in.docx",
            temp_dir="/tmp/r",
            output="out.docx",
            failed_stage="ol",
            fake_llm=True,
        )
        assert manifest.resume_hint().endswith("--fake-llm")
