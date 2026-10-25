"""The MCP status tool, and the registration/import boundaries around it.

`preflight()` itself lives in test_preflight.py; these are the adapter contracts:
status is served over MCP, never registered as a Hermes native tool, and the MCP
module may reach the driver only through the stdlib-only preflight leaf.
"""

import json
from pathlib import Path

import pytest

from jev_driver import preflight as pf
from plugin import STATUS_PARAMETERS

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.usefixtures("clean_env")

# --- MCP status --------------------------------------------------------


def test_tools_list_includes_status(mcp_mod):
    tools = {t["name"]: t for t in mcp_mod._tool_list()}
    assert "status" in tools
    assert tools["status"]["inputSchema"] == STATUS_PARAMETERS
    assert tools["status"]["inputSchema"]["properties"] == {}
    assert tools["status"]["inputSchema"]["additionalProperties"] is False
    assert tools["status"]["description"]


def test_tools_list_via_dispatch(mcp_mod):
    res = mcp_mod.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in res["result"]["tools"]}
    assert {"drive", "read", "status"} <= names


def test_call_status_works_with_no_browser(monkeypatch, mcp_mod):
    mod = mcp_mod
    monkeypatch.setattr(mod.h, "run_drive", lambda payload: pytest.fail("status launched a drive"))
    monkeypatch.setattr(mod.h, "run_read", lambda payload: pytest.fail("status launched a read"))
    res = mod.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "status", "arguments": {}}}
    )
    assert res["result"]["isError"] is False
    body = json.loads(res["result"]["content"][0]["text"])
    assert body["decision_key"] == "missing"
    assert body["ready"] is False
    assert "driver_key" not in body


def test_call_status_never_leaks_a_key(monkeypatch, mcp_mod):
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-mcp-secret")
    res = mcp_mod.dispatch(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "status", "arguments": {}}}
    )
    text = res["result"]["content"][0]["text"]
    assert "sk-mcp-secret" not in text
    assert json.loads(text)["decision_key"] == "ok"


def test_call_status_takes_no_arguments(mcp_mod):
    """The schema is closed and empty, so arguments are irrelevant either way."""
    mod = mcp_mod
    res = mod.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "status", "arguments": {"goal": "x"}},
        }
    )
    assert res["result"]["isError"] is False
    assert "ready" in json.loads(res["result"]["content"][0]["text"])


def _registered_tool_names(source: str) -> set[str]:
    """Every tool name handed to ctx.register_tool, whatever the calling style.

    AST-based on purpose: a line grep misses `name=` on its own line and misses
    positional calls entirely, so a registration could slip past it.
    """
    import ast

    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "register_tool"):
            continue
        for keyword in node.keywords:
            if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                if isinstance(keyword.value.value, str):
                    names.add(keyword.value.value)
        # Positional: ctx.register_tool("status", ...)
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            names.add(node.args[0].value)
    return names


def test_status_is_not_registered_as_a_hermes_native_tool():
    """Statuses are an adapter-level concern; Hermes keeps exactly two native tools."""
    import plugin

    # No schema block to register even if someone tried.
    assert not hasattr(plugin, "STATUS_SCHEMA")

    source = (ROOT / "plugin" / "__init__.py").read_text()
    registered = _registered_tool_names(source)
    # The two real tools prove the extractor sees keyword registrations at all.
    assert {"drive", "read"} <= registered, registered
    assert "status" not in registered, registered


# Each entry is a complete ctx.register_tool(...) call that WOULD register
# status with Hermes. Four spellings, because a line grep only catches one.
_LEAK_STYLES = [
    # name= on a line of its own: the case the old grep-based guard missed.
    '    ctx.register_tool(\n'
    '        name=\n'
    '            "status",\n'
    '        toolset="wwwdrive",\n'
    '        schema=STATUS_SCHEMA,\n'
    '    )\n',
    # The natural multi-line spelling, copied from the two real registrations.
    '    ctx.register_tool(\n'
    '        name="status",\n'
    '        toolset="wwwdrive",\n'
    '        schema=STATUS_SCHEMA,\n'
    '        handler=handle,\n'
    '    )\n',
    # Positional: ctx.register_tool("status", ...)
    '    ctx.register_tool("status", "jev", STATUS_SCHEMA, handle)\n',
    # Every argument keyworded on one line.
    '    ctx.register_tool(name="status", toolset="wwwdrive", schema=STATUS_SCHEMA, handler=handle)\n',
]


@pytest.mark.parametrize("call", _LEAK_STYLES, ids=range(len(_LEAK_STYLES)))
def test_registration_guard_catches_every_call_style(call):
    """Prove the guard bites.

    Each snippet would register status with Hermes if it reached register(),
    and each must be caught, so the real assertion in the test above cannot be
    passing for the wrong reason (e.g. an extractor that finds nothing at all).
    """
    source = (ROOT / "plugin" / "__init__.py").read_text()
    mutated = f"{source}\n\ndef _leak(ctx, handle):\n{call}"
    names = _registered_tool_names(mutated)
    assert "status" in names, f"extractor missed this registration style:\n{call}"
    # And the guard's own conclusion therefore flips to failing.
    assert not ({"drive", "read"} <= names and "status" not in names)


def test_preflight_does_not_import_the_plugin():
    """preflight must answer on its own: the MCP status tool imports it for the
    checks, and a status that needed the Hermes shell could not report a
    Hermes shell that is missing."""
    source = Path(pf.__file__).read_text()
    assert "from plugin" not in source and "import plugin" not in source


def test_mcp_module_does_not_import_the_browser_loop():
    """The MCP server may reach jev_driver only through the stdlib-only preflight
    leaf: nothing that opens a browser, a socket, or a subprocess may be imported."""
    import ast

    source = (ROOT / "jev_driver" / "mcp.py").read_text()
    assert "from jev_driver.preflight import preflight" in source

    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    driver_modules = {m for m in modules if m.split(".")[0] == "jev_driver"}
    assert driver_modules == {"jev_driver.preflight"}, driver_modules
    for module in driver_modules:
        assert not {"cli", "discover", "cdp", "browser"} & set(module.split(".")), module
