# Bambu Studio MCP Server (`bambu-studio-mcp`)

<img src="docs/logo.svg" alt="bambu-studio-mcp logo" width="120">

Safe **Tier-1 Model Context Protocol (MCP)** server for automating and inspecting **Bambu Studio** on Windows (`stdio` transport).

`bambu-studio-mcp` is a Windows-first `stdio` MCP server for three local Bambu Studio surfaces:
1. **Preset & Configuration Engine**: Safely parses `BambuStudio.conf` (stripping `# MD5 checksum` comments and redacting credentials), searches system/user presets, recursively resolves `"inherits"` + `"include"` chains, and installs validated custom filament presets.
2. **Mesh Validation, Headless CLI Slicing & `.3mf` Verification**: Validates binary/ASCII STL bounds & closed-manifold edge pairing, isolates `bambu-studio.exe` `cwd` (containing `result.json` side-effects), enforces `curr_bed_type` (e.g. `Textured PEI Plate`), and verifies `Metadata/slice_info.config` + `Metadata/plate_*.gcode` nozzle/bed temperatures.
3. **Live Window Inspection & Safe View Switching**: Captures silent `PrintWindow` screenshots and UIA labels via WinPilot (or Win32 fallback) without stealing focus, and switches strictly between safe view tabs (`home`, `prepare`, `preview`, `device`).

## Mandatory Safety Boundary
`bambu-studio-mcp` is strictly **Tier-1 local**:
- **No** automated clicking of `Print plate` or sending print jobs to a physical printer.
- **No** automated heater or motion commands.
- **No** authentication/cloud/LAN access-code exposure or bypass.
- Physical prints are always reviewed visually in Bambu Studio and confirmed manually by the operator.

## Tool Catalog

| Tool | Purpose |
|---|---|
| `bambu_status` | Inspect Bambu Studio executable, AppData config (sanitized), CLI capabilities, and open windows |
| `bambu_list_presets` | Search system & user `machine`, `process`, and `filament` presets |
| `bambu_get_preset` | Resolve and return a flattened preset (`inherits` + `include` merged) |
| `bambu_create_filament_preset` | Create/install a custom user filament preset (`.json` + `.info`) with thermal sanity checks |
| `bambu_validate_mesh` | Validate binary/ASCII STL bounds, printer build-volume fit, and closed-manifold watertightness |
| `bambu_slice` | Validate mesh, flatten presets (`curr_bed_type` enforced), slice headlessly, and audit `.3mf` G-code |
| `bambu_inspect_3mf` | Inspect a `.3mf` archive's slice time, grams, meters, layers, settings, and G-code temperatures |
| `bambu_open_project` | Open a `.3mf`, `.stl`, `.step`, `.stp`, or `.obj` in Bambu Studio for manual review |
| `bambu_inspect_window` | Silently capture a live Bambu Studio window screenshot and read UIA labels/tabs |
| `bambu_switch_view` | Safely switch Bambu Studio view tab (`home`, `prepare`, `preview`, `device` only) |

## Antigravity MCP Configuration

From the repository root, install the local environment with `uv sync --dev`. Replace the example path below with the absolute path to your checkout; the server runs locally and does not require a cloud account. For live window capture and tab switching, optionally set `WINPILOT_ROOT` to your WinPilot checkout or `WINPILOT_PYTHON` to its venv interpreter.

```json
"bambu-studio": {
  "command": "C:\\path\\to\\bambu-studio-mcp\\.venv\\Scripts\\python.exe",
  "args": [
    "-m",
    "bambu_studio_mcp.server"
  ]
}
```
