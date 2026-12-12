"""Availability probes must answer for the interpreter the cells run under (#499).

Regression: ``AVAILABILITY`` was filled with ``__import__`` in the verifier's
own process, while the cells ran under ``--python`` / ``_select_interpreter``.
Launching with a Python that lacked nbformat therefore skipped all 15 ipynb
cells with ``nbformat not installed`` and exited 0, even though the cell
interpreter had it. These tests pin the probe to the interpreter argument, keep
optional dependencies out of the hard preflight, and turn an all-skipped run
into exit 2 instead of a silent green.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import format_matrix_verifier as fmv


@pytest.fixture(autouse=True)
def _isolated_availability(monkeypatch):
    """``refresh_availability`` writes the module global; restore it per test."""
    monkeypatch.setattr(fmv, "AVAILABILITY", dict(fmv.AVAILABILITY))


def _fake_python(installed: set[str], calls: list | None = None):
    """Stand-in for ``subprocess.run`` that answers ``python -c "import X"``."""
    def run(cmd, **kwargs):
        if calls is not None:
            calls.append((list(cmd), kwargs))
        module = cmd[2].removeprefix("import ")
        return subprocess.CompletedProcess(
            cmd, 0 if module in installed else 1, stdout="", stderr="",
        )
    return run


class TestRefreshAvailability:
    def test_pip_key_flips_with_the_interpreter(self, monkeypatch):
        env = {"PYTHONPATH": "/cells/site-packages"}
        monkeypatch.setattr(fmv.subprocess, "run", _fake_python({"nbformat"}))
        assert fmv.refresh_availability(Path("/cell/python"), env)["nbformat"] is True

        monkeypatch.setattr(fmv.subprocess, "run", _fake_python(set()))
        assert fmv.refresh_availability(Path("/cell/python"), env)["nbformat"] is False

    def test_probe_uses_the_given_interpreter_and_env(self, monkeypatch):
        calls = []
        env = {"PYTHONPATH": "/cells/site-packages"}
        monkeypatch.setattr(fmv.subprocess, "run", _fake_python(set(), calls))
        fmv.refresh_availability(Path("/cell/python"), env)

        assert calls
        assert all(cmd[0] == "/cell/python" for cmd, _ in calls)
        assert all(cmd[1] == "-c" for cmd, _ in calls)
        assert all(kwargs["env"] is env for _, kwargs in calls)
        assert all(kwargs["timeout"] == 120 for _, kwargs in calls)
        # Every pip-kind key was probed with the module its label maps to.
        assert {cmd[2] for cmd, _ in calls} == {
            f"import {module}" for module in fmv.AVAILABILITY_MODULES.values()
        }

    def test_aspose_label_probes_the_dotted_module(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            fmv.subprocess, "run", _fake_python({"aspose.email"}, calls))
        assert fmv.refresh_availability(Path("/cell/python"), {})["aspose_email"] is True
        assert "import aspose.email" in {cmd[2] for cmd, _ in calls}

    def test_crashing_probe_is_unavailable_not_an_exception(self, monkeypatch):
        def boom(cmd, **kwargs):
            raise OSError("interpreter vanished")

        monkeypatch.setattr(fmv.subprocess, "run", boom)
        result = fmv.refresh_availability(Path("/cell/python"), {})
        assert all(result[key] is False for key in fmv.AVAILABILITY_MODULES)


class TestPreflightOnlyPipelinePackages:
    def test_missing_optional_deps_do_not_fail_preflight(self, monkeypatch):
        monkeypatch.setattr(
            fmv.subprocess, "run",
            _fake_python({"opp.cli", "ol_cli", "orf"}),
        )
        missing = fmv.preflight(Path("/cell/python"), {})
        assert missing == []
        assert "nbformat" not in missing
        assert "aspose.email" not in missing

    def test_pipeline_packages_are_still_required(self, monkeypatch):
        monkeypatch.setattr(
            fmv.subprocess, "run",
            _fake_python({"nbformat", "weasyprint", "aspose.email", "extract_msg"}),
        )
        assert set(fmv.preflight(Path("/cell/python"), {})) == {
            "opp.cli", "ol_cli", "orf",
        }

    def test_only_required_modules_are_probed(self, monkeypatch):
        calls = []
        monkeypatch.setattr(fmv.subprocess, "run", _fake_python(set(), calls))
        fmv.preflight(Path("/cell/python"), {})
        assert {cmd[2] for cmd, _ in calls} == {
            f"import {module}" for module in fmv.REQUIRED_MODULES
        }


def _cell(status: str, skip_reason: str = "") -> fmv.CellResult:
    return fmv.CellResult(
        "ipynb", "docx", "md", status, 0.0, skip_reason=skip_reason)


class TestMissingDepsExitCode:
    def test_all_skipped_for_missing_dep_is_exit_2(self):
        result = fmv.MatrixResult(
            cells=[_cell("skip", "nbformat not installed") for _ in range(15)])
        assert fmv._missing_dep_skips(result) == (15, ["nbformat"])
        assert fmv._missing_deps_exit_code(result) == 2

    def test_allow_missing_deps_turns_that_into_0(self):
        result = fmv.MatrixResult(
            cells=[_cell("skip", "nbformat not installed")])
        assert fmv._missing_deps_exit_code(result, allow_missing_deps=True) == 0

    def test_one_pass_keeps_the_existing_verdict(self):
        result = fmv.MatrixResult(cells=[
            _cell("pass"),
            _cell("skip", "nbformat not installed"),
        ])
        assert fmv._missing_deps_exit_code(result) == 0

    def test_content_skip_is_not_a_missing_dep(self):
        result = fmv.MatrixResult(
            cells=[_cell("skip", fmv.MD_CSV_TABLE_SKIP_REASON)])
        assert fmv._missing_dep_skips(result) == (0, [])
        assert fmv._missing_deps_exit_code(result) == 0

    def test_failures_still_exit_1(self):
        result = fmv.MatrixResult(cells=[_cell("fail")])
        assert fmv._missing_deps_exit_code(result) == 1


class TestProbeSemantics:
    def test_pandoc_stays_available_without_a_binary(self, monkeypatch):
        monkeypatch.setattr(fmv, "_which", lambda name: False)
        monkeypatch.setattr(fmv.subprocess, "run", _fake_python(set()))
        assert fmv.refresh_availability(Path("/cell/python"), {})["pandoc"] is True

    def test_md2pptx_is_still_probed_as_a_binary(self, monkeypatch):
        probed = []
        monkeypatch.setattr(fmv, "_which", lambda name: probed.append(name) or True)
        monkeypatch.setattr(fmv.subprocess, "run", _fake_python(set()))
        result = fmv.refresh_availability(Path("/cell/python"), {})
        assert result["md2pptx"] is True
        # e2e#504 added pdflatex/xelatex as binary keys too, so this asserts the
        # *kind* (md2pptx is still a PATH lookup) rather than an exact list.
        assert "md2pptx" in probed
        # Every PATH lookup must be a binary-kind key (pandoc is probed on its
        # own path, so this is a subset check, not an equality).
        binary_keys = {
            key
            for key, (kind, _manifest) in fmv.KNOWN_ENV_DEPENDENCIES.items()
            if kind == "binary"
        }
        assert set(probed) <= binary_keys
