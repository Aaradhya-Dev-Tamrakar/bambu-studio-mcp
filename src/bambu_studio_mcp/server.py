"""Bambu Studio MCP Server (stdio transport, Tier-1 safe automation)."""

from __future__ import annotations

import logging
import sys
from dataclasses import asdict
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from bambu_studio_mcp import core, window

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("bambu_studio_mcp")

mcp = MCPServer(
    "bambu-studio",
    instructions=(
        "Safe Tier-1 Bambu Studio MCP server. Supports preset discovery and flattening, "
        "custom filament preset creation, STL mesh validation, headless CLI slicing, "
        ".3mf G-code thermal verification, opening projects for visual review, and silent "
        "live-window inspection. Physical printing ('Print plate') always stays manual."
    ),
)


@mcp.tool()
def bambu_status(probe_cli: bool = False) -> dict[str, Any]:
    """Inspect Bambu Studio installation, sanitized config, open windows, and optional CLI probe."""
    status = core.get_status(probe_cli=probe_cli)
    status["open_windows"] = window.list_studio_windows()
    return status


@mcp.tool()
def bambu_list_presets(
    category: Literal["machine", "process", "filament"],
    query: str | None = None,
    include_system: bool = True,
    include_user: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    """List or search system and user machine/process/filament presets in Bambu Studio AppData."""
    return core.list_presets(
        category=category,
        query=query,
        include_system=include_system,
        include_user=include_user,
        limit=limit,
    )


@mcp.tool()
def bambu_get_preset(
    category: Literal["machine", "process", "filament"],
    name_or_path: str,
) -> dict[str, Any]:
    """Resolve and return a flattened preset JSON ('inherits' and 'include' merged)."""
    return core.get_flattened_preset(category=category, name_or_path=name_or_path)


@mcp.tool()
def bambu_create_filament_preset(
    name: str,
    base_preset: str = core.DEFAULT_FILAMENT_BASE,
    overrides: dict[str, Any] | None = None,
    install: bool = True,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Create a custom filament preset (.json + .info in User folder and/or flattened CLI JSON)."""
    return core.create_user_filament_preset(
        name=name,
        base_preset=base_preset,
        overrides=overrides,
        install=install,
        output_dir=output_dir,
    )


@mcp.tool()
def bambu_validate_mesh(
    stl_path: str,
    build_volume_x_mm: float = 256.0,
    build_volume_y_mm: float = 256.0,
    build_volume_z_mm: float = 256.0,
) -> dict[str, Any]:
    """Validate binary/ASCII STL bounds against printer volume and closed-manifold edge pairing."""
    res = core.validate_stl(
        stl_path=stl_path,
        build_volume_mm=(build_volume_x_mm, build_volume_y_mm, build_volume_z_mm),
    )
    return asdict(res)


@mcp.tool()
def bambu_slice(
    input_paths: list[str],
    output_dir: str,
    machine_preset: str = core.DEFAULT_MACHINE_PRESET,
    process_preset: str = core.DEFAULT_PROCESS_PRESET,
    filament_preset: str = core.DEFAULT_FILAMENT_BASE,
    bed_type: str = core.DEFAULT_BED_TYPE,
    output_3mf_name: str | None = None,
    arrange: bool = False,
    orient: bool = False,
    repetitions: int = 1,
    process_overrides: dict[str, Any] | None = None,
    filament_overrides: dict[str, Any] | None = None,
    debug_level: int = 2,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    """Validate inputs, flatten presets, slice headlessly via Bambu Studio CLI, and audit .3mf."""
    return core.slice_model(
        input_paths=input_paths,
        output_dir=output_dir,
        machine_preset=machine_preset,
        process_preset=process_preset,
        filament_preset=filament_preset,
        bed_type=bed_type,
        output_3mf_name=output_3mf_name,
        arrange=arrange,
        orient=orient,
        repetitions=repetitions,
        process_overrides=process_overrides,
        filament_overrides=filament_overrides,
        debug_level=debug_level,
        timeout_sec=timeout_sec,
    )


@mcp.tool()
def bambu_inspect_3mf(threemf_path: str) -> dict[str, Any]:
    """Inspect a .3mf archive for print time, filament weight/meters, layers, and G-code temps."""
    return asdict(core.inspect_3mf(threemf_path=threemf_path))


@mcp.tool()
def bambu_open_project(file_path: str) -> dict[str, Any]:
    """Open a .3mf, .stl, .step, .stp, or .obj in Bambu Studio for manual Print plate review."""
    return core.open_in_bambu_studio(file_path=file_path)


@mcp.tool()
def bambu_inspect_window(
    pid: int | None = None,
    title_contains: str | None = None,
    output_screenshot: str | None = None,
    max_uia_depth: int = 5,
) -> dict[str, Any]:
    """Silently capture a Bambu Studio window screenshot and read UIA labels."""
    return window.inspect_studio_window(
        pid=pid,
        title_contains=title_contains,
        output_screenshot=output_screenshot,
        max_uia_depth=max_uia_depth,
    )


@mcp.tool()
def bambu_switch_view(
    tab: Literal["home", "prepare", "preview", "device"],
    pid: int | None = None,
    title_contains: str | None = None,
) -> dict[str, Any]:
    """Safely switch Bambu Studio view tab (strictly whitelisted to home/prepare/preview/device)."""
    return window.switch_studio_tab(tab=tab, pid=pid, title_contains=title_contains)


def main() -> None:
    """Run the Bambu Studio MCP server over stdio."""
    logger.info("Starting bambu-studio-mcp over stdio")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
