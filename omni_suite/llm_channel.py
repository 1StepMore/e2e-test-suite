"""Capability-based LLM channel detection for the suite gate.

The only question this module asks is: **can OL's own configuration resolve at
least one usable model for every role?**  It deliberately does not know the
name of any vendor key.  A user with an OpenAI-compatible gateway, DeepSeek,
Anthropic, a company proxy, local Ollama, or a private profile in their own
``local.yaml`` is configured; a user with nothing is not (fail-closed).

The logic mirrors the two OL surfaces that decide this at runtime:

* ``ol_config.resolver.resolve_config_path`` — config precedence.
* ``ol_pool.router.partition_usable_models`` / ``_unresolved_env_vars`` —
  a model is usable only when every ``${VAR}`` in its ``model`` / ``api_key``
  / ``base_url`` resolves to a non-empty value, and a role with zero usable
  models is a hard error.

It re-implements them with only stdlib + PyYAML rather than importing OL, so
the gate stays importable on the fail-fast path (OL's loader pulls in pydantic,
litellm and the terminology stack).  If OL changes its resolution rules, this
module must change with it — that coupling is the price of a lightweight gate.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

_SUITE_ROOT = Path(__file__).resolve().parents[1]

#: OL's ``config/local.yaml`` overlay (level 2, cwd-relative) and the
#: repo-shipped fallback (level 4). ``OL_CONFIG_PATH`` is level 3.
_LOCAL_CONFIG_RELPATH = "config/local.yaml"
_CONFIG_PATH_ENV_VAR = "OL_CONFIG_PATH"
_DEFAULT_CONFIG = _SUITE_ROOT / "Omni_Localizer" / "config" / "default.yaml"

#: OL loads ``Omni_Localizer/.env`` with ``setdefault`` inside
#: ``ol_config.loader.load_config``. Honour the same source so the gate reads
#: the same environment the pipeline will actually run with. Tests override
#: this path to stay hermetic.
_OL_DOTENV = _SUITE_ROOT / "Omni_Localizer" / ".env"

#: The roles OL's ModelPool requires — ``partition_usable_models`` iterates
#: exactly these four and raises ``ModelPoolInitError`` if any is starved.
_ROLES = ("translation", "judging", "restoration", "profiling")

#: Fields whose ``${VAR}`` references make a model unusable when unresolved.
_RESOLVED_FIELDS = ("model", "api_key", "base_url")

_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def resolve_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the OL YAML config the same way the OL CLI does.

    Precedence (mirrors ``ol_config.resolver.resolve_config_path``, minus the
    explicit ``--config`` flag which a gate has no way to receive):

    1. ``config/local.yaml`` relative to the current working directory, when
       it is a file (the ``ol init`` overlay).
    2. ``$OL_CONFIG_PATH`` when non-empty.
    3. The repo-shipped ``Omni_Localizer/config/default.yaml``.

    An empty ``OL_CONFIG_PATH`` is treated as unset — the same falsy-get
    semantics as OL's resolver.  The returned path is not existence-checked;
    :func:`llm_channel_available` reports an unreadable config as unavailable.
    """
    source: Mapping[str, str] = env if env is not None else os.environ

    local = Path(_LOCAL_CONFIG_RELPATH)
    if local.is_file():
        return local

    env_path = source.get(_CONFIG_PATH_ENV_VAR)
    if env_path:
        return Path(env_path)

    return _DEFAULT_CONFIG


def _effective_source(env: Mapping[str, str] | None) -> dict[str, str]:
    """The environment used to resolve ``${VAR}`` refs: caller env first,
    ``Omni_Localizer/.env`` filling gaps (``setdefault`` semantics), which is
    what ``ol_config.loader._load_env_file`` does at runtime.
    """
    source = dict(env) if env is not None else dict(os.environ)
    try:
        lines = _OL_DOTENV.read_text(encoding="utf-8").splitlines()
    except OSError:
        return source
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and key not in source:
            source[key] = value.strip()
    return source


def _is_resolvable(value: Any, source: Mapping[str, str]) -> bool:
    """True when every ``${VAR}`` in *value* resolves to a non-empty value.

    Mirrors ``ol_pool.router._unresolved_env_vars``: unset **and empty**
    variables both make a reference unusable. Non-string / absent fields are
    inert (OL's ``_unresolved_env_vars`` skips them too).
    """
    if not isinstance(value, str):
        return True
    for name in _ENV_REF_RE.findall(value):
        if not source.get(name):
            return False
    return True


def _entry_usable(entry: Any, source: Mapping[str, str]) -> bool:
    """True when one pool entry has no unusable ``${VAR}`` reference."""
    if not isinstance(entry, dict):
        return False
    return all(_is_resolvable(entry.get(field), source) for field in _RESOLVED_FIELDS)


def llm_channel_available(env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """Whether OL's config yields >= 1 usable model for every role.

    Args:
        env: Optional environment to resolve against (the validation engine
            passes its effective env). ``None`` means ``os.environ``.

    Returns:
        ``(True, reason)`` when every role has at least one usable model;
        ``(False, reason)`` when the config cannot be loaded or any role has
        zero usable models.  Reasons are stable tokens plus provenance (the
        config path, the starved role names) — never key values and never a
        vendor key name, so the message can be printed to agents safely.
    """
    source = _effective_source(env)
    config_path = resolve_config_path(source)

    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - any load failure is fail-closed
        return False, f"ol-config-load-failed ({config_path}): {type(exc).__name__}"
    if not isinstance(data, dict):
        return False, f"ol-config-load-failed ({config_path}): not a mapping"

    pool = data.get("llm_pool")
    if not isinstance(pool, dict):
        return False, f"ol-config-load-failed ({config_path}): no llm_pool"

    # Only roles the profile actually declares are gated. A profile that never
    # lists a role (the CI fixture ``test_universal.yaml`` predates
    # ``profiling``) must not be reported as starved: whether that role is
    # optional is OL's decision, not the suite's. A profile that lists a role
    # with zero usable entries is still a hard failure.
    declared = [role for role in _ROLES if pool.get(role)]
    if not declared:
        return (
            False,
            f"no-usable-llm-model ({config_path}; no roles declared)",
        )
    starved = [
        role
        for role in declared
        if not any(_entry_usable(entry, source) for entry in (pool.get(role) or []))
    ]
    if starved:
        return (
            False,
            f"no-usable-llm-model ({config_path}; starved roles: {', '.join(starved)})",
        )
    return True, f"ol-config-usable ({config_path})"
