"""Regression lock: the LLM gate is a capability check, not a vendor list.

The suite used to ask "does this machine hold one of the keys on our list?".
It now asks the single question that actually decides whether a pipeline can
run: **can OL's own config resolve at least one usable model for every role?**
(e2e-test-suite#473).  That makes an OpenAI-compatible endpoint triple, a
private profile in a user's own ``local.yaml``, and any preconfigured profile
equivalent — and a machine with nothing available ``unconfigured``.

No provider key list lives in the gate or in these tests. The fixtures below
declare only ``${VAR}`` references in an OL-shaped config: the same shape OL's
``partition_usable_models`` reads at runtime.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from omni_suite import llm_channel

SUITE_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = SUITE_ROOT / "scenarios"

#: An OL-shaped pool: every role resolves through the generic triple only.
#: No vendor name appears here or anywhere else in this module.
CAPABILITY_CONFIG = """\
project_id: llm-capability-contract
source_lang: en
target_lang: zh
llm_pool:
  translation:
  - provider: openai
    model: ${LLM_MODEL}
    api_key: ${LLM_API_KEY}
    base_url: ${LLM_BASE_URL}
  judging:
  - provider: openai
    model: ${LLM_MODEL}
    api_key: ${LLM_API_KEY}
    base_url: ${LLM_BASE_URL}
  restoration:
  - provider: openai
    model: ${LLM_MODEL}
    api_key: ${LLM_API_KEY}
    base_url: ${LLM_BASE_URL}
  profiling:
  - provider: openai
    model: ${LLM_MODEL}
    api_key: ${LLM_API_KEY}
    base_url: ${LLM_BASE_URL}
"""

#: A tier-2 scenario whose only prerequisite is the capability gate.
REQUIRES_LLM_SCENARIO = """\
name: llm-capability-contract
description: "Runs only when OL's config resolves a usable model for every role."
level: agent-user
tier: 2
requires_llm: true
steps:
  - name: "must never be dispatched while unconfigured"
    kind: cli
    command: "false"
    expect:
      exit_code: 0
"""

_TRIPLE = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")


def _capability_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point OL at a deterministic config and neutralise its ``.env`` autoload.

    chdir to a clean tmp dir so the cwd-relative
    ``config/local.yaml`` overlay cannot leak a different config into the
    resolution order.
    """
    config_path = tmp_path / "capability.yaml"
    config_path.write_text(CAPABILITY_CONFIG, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(llm_channel, "_OL_DOTENV", tmp_path / "absent.env")
    monkeypatch.setenv("OL_CONFIG_PATH", str(config_path))
    for key in _TRIPLE:
        monkeypatch.delenv(key, raising=False)
    return config_path


class TestCapabilityGate:
    """``llm_channel_available()`` and the production CLI gate agree."""

    def test_generic_triple_resolves_the_channel(self, tmp_path, monkeypatch):
        from omni_suite import cli

        _capability_env(tmp_path, monkeypatch)
        monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8899/v1")
        monkeypatch.setenv("LLM_MODEL", "local-model")
        monkeypatch.setenv("LLM_API_KEY", "sk-test")

        available, reason = llm_channel.llm_channel_available()
        assert available is True, reason
        assert "ol-config-usable" in reason
        cli._validate_env(require_llm=True)  # must not raise SystemExit

    def test_unreferenced_provider_key_does_not_open_the_gate(
        self, tmp_path, monkeypatch
    ):
        """A key in the environment that OL's config never references is
        not a channel — the gate does not know or care what a vendor is.
        """
        from omni_suite import cli

        _capability_env(tmp_path, monkeypatch)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

        available, reason = llm_channel.llm_channel_available()
        assert available is False, reason
        assert "no-usable-llm-model" in reason
        with pytest.raises(SystemExit) as excinfo:
            cli._validate_env(require_llm=True)
        assert excinfo.value.code == 1

    def test_nothing_configured_fails_closed_with_actionable_guidance(
        self, tmp_path, monkeypatch, capsys
    ):
        from omni_suite import cli

        _capability_env(tmp_path, monkeypatch)
        with pytest.raises(SystemExit) as excinfo:
            cli._validate_env(require_llm=True)
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "LLM_BASE_URL" in err and "LLM_MODEL" in err and "LLM_API_KEY" in err
        assert "local.yaml" in err
        assert "OPENAI_API_KEY" not in err

    def test_partial_triple_fails_closed(self, tmp_path, monkeypatch):
        _capability_env(tmp_path, monkeypatch)
        monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8899/v1")
        monkeypatch.setenv("LLM_MODEL", "local-model")
        # LLM_API_KEY deliberately absent
        available, reason = llm_channel.llm_channel_available()
        assert available is False, reason
        assert "no-usable-llm-model" in reason


class TestRequiresLlmScenarioGate:
    """``requires_llm: true`` is fail-closed at the scenario level."""

    def test_no_channel_means_unconfigured_and_no_steps_run(
        self, tmp_path, monkeypatch
    ):
        from omni_mcp.validation.engine import run_scenarios

        config_path = _capability_env(tmp_path, monkeypatch)
        scenarios_dir = tmp_path / "scenarios"
        scenarios_dir.mkdir()
        (scenarios_dir / "sample.yaml").write_text(
            REQUIRES_LLM_SCENARIO, encoding="utf-8"
        )

        run = run_scenarios(
            scenarios_dir,
            env={"OL_CONFIG_PATH": str(config_path)},
            runs_dir=tmp_path / "runs",
            persist=False,
        )
        result = run.scenarios[0]
        assert result.status == "unconfigured", result.summary
        assert result.steps == [], "no step may be dispatched while unconfigured"
        assert any("no-usable-llm-model" in m for m in result.missing_env)

    def test_generic_triple_configures_the_scenario(self, tmp_path, monkeypatch):
        from omni_mcp.validation.engine import run_scenarios

        config_path = _capability_env(tmp_path, monkeypatch)
        for key, value in zip(
            _TRIPLE,
            ("http://127.0.0.1:8899/v1", "local-model", "sk-test"),
        ):
            monkeypatch.setenv(key, value)
        scenarios_dir = tmp_path / "scenarios"
        scenarios_dir.mkdir()
        (scenarios_dir / "sample.yaml").write_text(
            REQUIRES_LLM_SCENARIO, encoding="utf-8"
        )

        env = {"OL_CONFIG_PATH": str(config_path)}
        env.update({key: os.environ[key] for key in _TRIPLE})
        run = run_scenarios(
            scenarios_dir, env=env, runs_dir=tmp_path / "runs", persist=False
        )

        result = run.scenarios[0]
        assert result.status != "unconfigured", result.summary
        # The step itself is `false`, so a dispatched run must be graded,
        # never silently skipped.
        assert len(result.steps) == 1

    def test_requires_llm_coexists_with_requires_env(self, tmp_path, monkeypatch):
        """With the capability gate declared, all layers are independent."""
        from omni_mcp.validation.engine import _missing_env

        _capability_env(tmp_path, monkeypatch)
        scenario = {"requires_env": ["PRESENT_VAR"], "requires_llm": True}
        env = {"PRESENT_VAR": "1", "OL_CONFIG_PATH": str(tmp_path / "capability.yaml")}
        assert _missing_env(scenario, env)  # LLM unusable despite the AND var

        monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8899/v1")
        monkeypatch.setenv("LLM_MODEL", "local-model")
        monkeypatch.setenv("LLM_API_KEY", "sk-test")
        env.update({key: os.environ[key] for key in _TRIPLE})
        assert _missing_env(scenario, env) == []


class TestScenariosNeverNameVendors:
    """Keep capability declarations from rotting back into key lists."""

    def test_no_scenario_yaml_contains_an_api_key_literal(self):
        offenders = [
            str(path.relative_to(SUITE_ROOT))
            for path in sorted(SCENARIOS.rglob("*.yaml"))
            if "_API_KEY" in path.read_text(encoding="utf-8")
        ]
        assert not offenders, (
            "scenarios must declare `requires_llm: true`, not vendor keys: "
            f"{offenders}"
        )

    def test_tier2_scenarios_declare_requires_llm(self):
        missing = []
        for path in sorted(SCENARIOS.rglob("*.yaml")):
            text = path.read_text(encoding="utf-8")
            if "tier: 2" in text and "requires_llm: true" not in text:
                missing.append(str(path.relative_to(SUITE_ROOT)))
        assert not missing, f"tier-2 scenarios without the capability gate: {missing}"
