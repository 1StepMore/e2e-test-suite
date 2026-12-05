"""Regression for #487 — mcp 2.x exposes ``is_error``, never ``isError``.

mcp 2.x renamed ``CallToolResult.isError`` to ``is_error``; ``isError`` is only
a pydantic serialization alias and does **not** exist as a Python attribute.
Reading it raised ``AttributeError`` on every MCP-channel matrix cell.

Every stand-in below deliberately has **no** ``isError`` attribute, so a
regression back to the old spelling fails here instead of passing silently.
No real MCP server and no network are involved: the fake session returns a
pre-built ``CallToolResult``-shaped object.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

from mcp.types import CallToolResult

SUITE_ROOT = Path(__file__).resolve().parents[2]

_MATRIX_VERIFIER_MODULE = None


def _load_matrix_verifier():
    """Load ``scripts/mcp_matrix_verifier.py`` by path (not an importable pkg)."""
    global _MATRIX_VERIFIER_MODULE
    if _MATRIX_VERIFIER_MODULE is not None:
        return _MATRIX_VERIFIER_MODULE

    path = SUITE_ROOT / "scripts" / "mcp_matrix_verifier.py"
    spec = importlib.util.spec_from_file_location("_mcp_matrix_verifier_487", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    # Register before exec: dataclasses look the defining module up in
    # sys.modules to resolve annotations, and a path-loaded module is absent.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    _MATRIX_VERIFIER_MODULE = module
    return module


class _FakeSession:
    """Only ``call_tool`` exists — the adapter must not need anything else."""

    def __init__(self, result):
        self._result = result

    async def call_tool(self, name, arguments):
        return self._result


def _mcp2_result(*, is_error: bool, text: str | None = None):
    """A 2.x-shaped result: ``is_error`` only, no ``isError`` attribute."""
    content = [types.SimpleNamespace(text=text)] if text is not None else []
    result = types.SimpleNamespace(content=content, is_error=is_error)
    assert not hasattr(result, "isError"), "stand-in must not expose isError"
    return result


def test_installed_mcp_exposes_is_error_not_isError():
    """The premise of #487 still holds for the installed mcp version."""
    result = CallToolResult(content=[])
    assert hasattr(result, "is_error")
    assert not hasattr(result, "isError")


def test_matrix_adapter_reports_tool_error():
    matrix_verifier = _load_matrix_verifier()
    adapter = matrix_verifier._MCPSessionAdapter(
        _FakeSession(_mcp2_result(is_error=True))
    )

    out = asyncio.run(adapter.call_tool("ping", {}))

    assert out["success"] is False
    assert out["isError"] is True


def test_matrix_adapter_parses_json_when_not_error():
    matrix_verifier = _load_matrix_verifier()
    adapter = matrix_verifier._MCPSessionAdapter(
        _FakeSession(_mcp2_result(is_error=False, text='{"success": true}'))
    )

    out = asyncio.run(adapter.call_tool("ping", {}))

    assert out == {"success": True}


def test_dispatch_protocol_response_reports_tool_error():
    from omni_mcp.validation.dispatch import _protocol_response

    out = _protocol_response(_mcp2_result(is_error=True, text="boom"))

    assert out["success"] is False
    assert out["is_error"] is True
    assert out["error"] == "boom"
