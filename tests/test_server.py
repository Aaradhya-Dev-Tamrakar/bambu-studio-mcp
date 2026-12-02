"""MCP Server registration and schema tests for bambu_studio_mcp.server."""

from __future__ import annotations

import asyncio

from bambu_studio_mcp.server import mcp

EXPECTED_TOOLS = {
    "bambu_status",
    "bambu_list_presets",
    "bambu_get_preset",
    "bambu_create_filament_preset",
    "bambu_validate_mesh",
    "bambu_slice",
    "bambu_inspect_3mf",
    "bambu_open_project",
    "bambu_inspect_window",
    "bambu_switch_view",
}


def test_mcp_tools_registered() -> None:
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description
        assert tool.input_schema is not None
