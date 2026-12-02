"""Core Bambu Studio automation engine (presets, STL validation, CLI slicing, 3MF audit)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

A1_BUILD_VOLUME_MM: tuple[float, float, float] = (256.0, 256.0, 256.0)
DEFAULT_MACHINE_PRESET = "Bambu Lab A1 0.4 nozzle"
DEFAULT_PROCESS_PRESET = "0.20mm Standard @BBL A1"
DEFAULT_FILAMENT_BASE = "Generic TPU @BBL A1"
DEFAULT_BED_TYPE = "Textured PEI Plate"

SUPPORTED_PROJECT_EXTS = {".3mf", ".stl", ".step", ".stp", ".obj"}

# Keys that must NEVER be returned by status/config inspection (INV-AI-PUSH-PROTECTION).
REDACTED_CONF_KEYS = {
    "access_code",
    "user_id",
    "token",
    "refresh_token",
    "account",
    "email",
    "password",
    "cookie",
    "session",
}

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

# Verified CLI switches from BambuStudio.dll startup.cli_setup / Slic3r::CLI::run.
VERIFIED_CLI_SWITCHES = [
    "--load-settings",
    "--load-filaments",
    "--load-defaultfila",
    "--load-filament-ids",
    "--slice",
    "--outputdir",
    "--export-3mf",
    "--debug",
    "--arrange",
    "--orient",
    "--rotate",
    "--rotate-x",
    "--rotate-y",
    "--scale",
    "--repetitions",
    "--convert-unit",
    "--assemble",
    "--ensure-on-bed",
    "--enable-timelapse",
    "--uptodate",
    "--check-preset",
]


@dataclass(frozen=True)
class StlValidationResult:
    """Validation metrics for an STL mesh against slicer and build-volume bounds."""

    path: str
    format: str
    triangle_count: int
    bounds_mm: dict[str, float]
    min_coords_mm: list[float]
    max_coords_mm: list[float]
    fits_build_volume: bool
    is_watertight_manifold: bool
    degenerate_triangles: int


@dataclass(frozen=True)
class SliceMetrics:
    """Parsed slicing estimates and thermal checks extracted from a .3mf archive."""

    threemf_path: str
    prediction_seconds: int | None
    prediction_formatted: str | None
    weight_grams: float | None
    filament_meters: float | None
    layer_count: int | None
    support_used: bool | None
    nozzle_temps_c: list[int]
    bed_temps_c: list[int]
    project_settings_summary: dict[str, Any]
    objects: list[str]


def find_bambu_exe(exe_override: Path | str | None = None) -> Path | None:
    """Locate bambu-studio.exe via override, BAMBU_STUDIO_EXE, or standard Windows paths."""
    candidates: list[Path] = []
    if exe_override:
        candidates.append(Path(exe_override))
    env_exe = os.environ.get("BAMBU_STUDIO_EXE")
    if env_exe:
        candidates.append(Path(env_exe))
    program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    candidates.extend(
        [
            Path(program_files) / "Bambu Studio" / "bambu-studio.exe",
            Path(program_files_x86) / "Bambu Studio" / "bambu-studio.exe",
        ]
    )
    if local_appdata:
        candidates.append(Path(local_appdata) / "Programs" / "Bambu Studio" / "bambu-studio.exe")
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_bambu_appdata(appdata_override: Path | str | None = None) -> Path:
    """Return the Bambu Studio AppData root (supports BAMBU_STUDIO_APPDATA override)."""
    if appdata_override:
        return Path(appdata_override)
    env_dir = os.environ.get("BAMBU_STUDIO_APPDATA")
    if env_dir:
        return Path(env_dir)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "BambuStudio"
    return Path.home() / "AppData" / "Roaming" / "BambuStudio"


def load_bambu_conf(conf_path: Path) -> dict[str, Any]:
    """Parse BambuStudio.conf safely by stripping '# MD5 checksum' comment lines."""
    raw_lines = conf_path.read_text(encoding="utf-8", errors="replace").splitlines()
    cleaned = "\n".join(line for line in raw_lines if not line.lstrip().startswith("#"))
    data: dict[str, Any] = json.loads(cleaned)
    return data


def _sanitize_conf_summary(conf: dict[str, Any]) -> dict[str, Any]:
    """Return non-sensitive metadata from BambuStudio.conf with all credentials stripped."""
    app = conf.get("app", {})
    presets = conf.get("presets", {})
    recent_projects = conf.get("recent_projects", {})
    safe_recent = (
        [str(v) for _, v in sorted(recent_projects.items())[:5]]
        if isinstance(recent_projects, dict)
        else []
    )
    top_keys = sorted(k for k in conf if k.lower() not in REDACTED_CONF_KEYS)
    return {
        "version": app.get("version"),
        "region": app.get("region"),
        "preset_folder": app.get("preset_folder", "default"),
        "curr_bed_type": app.get("curr_bed_type"),
        "developer_mode": app.get("developer_mode"),
        "configured_machine": presets.get("machine"),
        "configured_process": presets.get("process"),
        "configured_filaments": presets.get("filaments", []),
        "recent_projects": safe_recent,
        "non_sensitive_top_keys": top_keys,
    }


def _active_user_dir(appdata: Path, conf: dict[str, Any] | None = None) -> Path | None:
    """Resolve the active user preset directory (%APPDATA%/BambuStudio/user/<preset_folder>)."""
    if conf is None:
        conf_path = appdata / "BambuStudio.conf"
        conf = load_bambu_conf(conf_path) if conf_path.is_file() else {}
    folder = str(conf.get("app", {}).get("preset_folder", "default"))
    candidate = appdata / "user" / folder
    return candidate if candidate.is_dir() else None


def get_cli_capabilities(exe: Path) -> dict[str, Any]:
    """Probe bambu-studio.exe --help inside an isolated temp cwd to prevent stray result.json."""
    tmp = Path(tempfile.mkdtemp(prefix="bambu_cli_probe_"))
    try:
        proc = subprocess.run(
            [str(exe), "--help"],
            cwd=str(tmp),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return {
            "help_exit_code": proc.returncode,
            "result_json_emitted_to_cwd": (tmp / "result.json").is_file(),
            "verified_switches": list(VERIFIED_CLI_SWITCHES),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def get_status(
    appdata_dir: Path | str | None = None,
    exe_path: Path | str | None = None,
    probe_cli: bool = False,
) -> dict[str, Any]:
    """Inspect Bambu Studio binary, sanitized config, user preset folder, and CLI health."""
    appdata = find_bambu_appdata(appdata_dir)
    exe = find_bambu_exe(exe_path)
    conf_path = appdata / "BambuStudio.conf"
    conf = load_bambu_conf(conf_path) if conf_path.is_file() else {}
    summary = _sanitize_conf_summary(conf) if conf else {}
    user_dir = _active_user_dir(appdata, conf) if conf else None

    result: dict[str, Any] = {
        "bambu_exe": str(exe) if exe else None,
        "exe_found": bool(exe and exe.is_file()),
        "appdata_dir": str(appdata),
        "conf_exists": conf_path.is_file(),
        "system_bbl_dir_exists": (appdata / "system" / "BBL").is_dir(),
        "active_user_dir": str(user_dir) if user_dir else None,
        "config_summary": summary,
        "tier1_safety_policy": {
            "auto_print_allowed": False,
            "auto_heat_allowed": False,
            "manual_confirmation_required": True,
        },
    }
    if probe_cli and exe and exe.is_file():
        result["cli_probe"] = get_cli_capabilities(exe)
    return result


def list_presets(
    category: Literal["machine", "process", "filament"],
    query: str | None = None,
    include_system: bool = True,
    include_user: bool = True,
    limit: int = 100,
    appdata_dir: Path | str | None = None,
) -> dict[str, Any]:
    """List available machine, process, or filament presets in Bambu Studio AppData."""
    if category not in {"machine", "process", "filament"}:
        raise ValueError(f"Unsupported preset category: {category}")

    appdata = find_bambu_appdata(appdata_dir)
    conf_path = appdata / "BambuStudio.conf"
    conf = load_bambu_conf(conf_path) if conf_path.is_file() else {}
    user_dir = _active_user_dir(appdata, conf)

    roots: list[tuple[str, Path]] = []
    if include_user and user_dir is not None:
        roots.append(("user", user_dir / category))
    if include_system:
        roots.append(("system", appdata / "system" / "BBL" / category))

    needle = query.strip().lower() if query else None
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for scope, folder in roots:
        if not folder.is_dir():
            continue
        for p in sorted(folder.rglob("*.json")):
            name = p.stem
            if needle and needle not in name.lower():
                continue
            key = (scope, name)
            if key in seen:
                continue
            seen.add(key)
            items.append({"name": name, "scope": scope, "path": str(p)})

    total = len(items)
    truncated = total > limit
    return {
        "category": category,
        "query": query,
        "total": total,
        "truncated": truncated,
        "presets": items[:limit],
    }


def _find_preset_file(name_or_path: str | Path, category: str, search_dirs: list[Path]) -> Path:
    """Resolve a preset name or explicit file path across candidate preset directories."""
    candidate = Path(name_or_path)
    if candidate.is_file():
        return candidate
    raw_name = str(name_or_path)
    filename = raw_name if raw_name.endswith(".json") else f"{raw_name}.json"
    for base in search_dirs:
        direct = base / category / filename
        if direct.is_file():
            return direct
        cat_dir = base / category
        if cat_dir.is_dir():
            matches = list(cat_dir.rglob(filename))
            if matches:
                return matches[0]
    raise FileNotFoundError(
        f"Preset '{name_or_path}' not found in category '{category}' under {search_dirs}"
    )


def resolve_preset_chain(
    preset_name_or_path: str | Path,
    category: Literal["machine", "process", "filament"],
    system_dir: Path,
    user_dir: Path | None = None,
    overrides: dict[str, Any] | None = None,
    _visited: set[Path] | None = None,
) -> dict[str, Any]:
    """Flatten Bambu Studio preset inheritance ('inherits' + 'include') into a standalone dict."""
    if category not in {"machine", "process", "filament"}:
        raise ValueError(f"Unsupported preset category: {category}")

    search_dirs: list[Path] = []
    if user_dir is not None:
        search_dirs.append(user_dir)
    search_dirs.append(system_dir)

    target_file = _find_preset_file(preset_name_or_path, category, search_dirs).resolve()
    visited = set() if _visited is None else set(_visited)
    if target_file in visited:
        raise ValueError(f"Cyclic preset inheritance detected at {target_file}")
    visited.add(target_file)

    data: dict[str, Any] = json.loads(target_file.read_text(encoding="utf-8"))
    merged: dict[str, Any] = {}

    parent_name = data.get("inherits")
    if parent_name:
        merged.update(
            resolve_preset_chain(
                parent_name,
                category=category,
                system_dir=system_dir,
                user_dir=user_dir,
                overrides=None,
                _visited=visited,
            )
        )

    for include_name in data.get("include", []):
        include_file = _find_preset_file(include_name, category, search_dirs).resolve()
        include_data = json.loads(include_file.read_text(encoding="utf-8"))
        for key, value in include_data.items():
            if key not in {"type", "name", "from", "instantiation", "inherits", "include"}:
                merged[key] = value

    for key, value in data.items():
        if key not in {"inherits", "include", "instantiation"}:
            merged[key] = value

    if overrides:
        merged.update(overrides)

    merged.setdefault("type", category)
    merged["instantiation"] = "true"
    return merged


def get_flattened_preset(
    category: Literal["machine", "process", "filament"],
    name_or_path: str,
    appdata_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Load and flatten a preset from Bambu Studio AppData."""
    appdata = find_bambu_appdata(appdata_dir)
    system_dir = appdata / "system" / "BBL"
    user_dir = _active_user_dir(appdata)
    return resolve_preset_chain(
        name_or_path, category=category, system_dir=system_dir, user_dir=user_dir
    )


def _validate_thermal_overrides(overrides: dict[str, Any]) -> None:
    """Validate nozzle and bed temperature overrides against safe FDM operating bounds."""
    nozzle_keys = (
        "nozzle_temperature",
        "nozzle_temperature_initial_layer",
        "nozzle_temperature_range_low",
        "nozzle_temperature_range_high",
    )
    for key in nozzle_keys:
        if key in overrides:
            vals = overrides[key] if isinstance(overrides[key], list) else [overrides[key]]
            for v in vals:
                temp = float(v)
                if not (150.0 <= temp <= 320.0):
                    raise ValueError(f"{key}={temp} C is outside safe nozzle range [150, 320] C")

    bed_keys = (
        "hot_plate_temp",
        "hot_plate_temp_initial_layer",
        "textured_plate_temp",
        "textured_plate_temp_initial_layer",
    )
    for key in bed_keys:
        if key in overrides:
            vals = overrides[key] if isinstance(overrides[key], list) else [overrides[key]]
            for v in vals:
                temp = float(v)
                if not (0.0 <= temp <= 120.0):
                    raise ValueError(f"{key}={temp} C is outside safe bed range [0, 120] C")


def create_user_filament_preset(
    name: str,
    base_preset: str = DEFAULT_FILAMENT_BASE,
    overrides: dict[str, Any] | None = None,
    install: bool = True,
    output_dir: Path | str | None = None,
    appdata_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create a custom user filament preset (.json + .info) and/or flattened CLI JSON."""
    if not name or any(ch in name for ch in r'\/:*?"<>|'):
        raise ValueError(f"Invalid preset name: {name!r}")

    applied = dict(overrides or {})
    _validate_thermal_overrides(applied)

    appdata = find_bambu_appdata(appdata_dir)
    conf_path = appdata / "BambuStudio.conf"
    conf = load_bambu_conf(conf_path) if conf_path.is_file() else {}
    preset_folder = str(conf.get("app", {}).get("preset_folder", "default"))
    version = str(conf.get("app", {}).get("version", "2.6.0.5"))

    # Verify base preset exists and can be flattened cleanly.
    system_dir = appdata / "system" / "BBL"
    user_dir = appdata / "user" / preset_folder
    flattened = resolve_preset_chain(
        base_preset,
        category="filament",
        system_dir=system_dir,
        user_dir=user_dir if user_dir.is_dir() else None,
        overrides={**applied, "name": name, "filament_settings_id": [name]},
    )

    installed_paths: list[str] = []
    if install:
        filament_dir = user_dir / "filament"
        filament_dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "filament_extruder_variant": ["Direct Drive Standard"],
            "filament_settings_id": [name],
            "from": "User",
            "inherits": base_preset,
            "name": name,
            "version": version,
        }
        payload.update(applied)
        payload["filament_settings_id"] = [name]

        json_path = filament_dir / f"{name}.json"
        info_path = filament_dir / f"{name}.info"
        json_path.write_text(json.dumps(payload, indent=4) + "\n", encoding="utf-8")

        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:14].upper()
        info_content = "\n".join(
            [
                "sync_info = ",
                f"user_id = {preset_folder}",
                f"setting_id = PFUS{digest}",
                "base_id = GFSU99_01",
                f"updated_time = {int(time.time())}",
                "",
            ]
        )
        info_path.write_text(info_content, encoding="utf-8")
        installed_paths = [str(json_path), str(info_path)]

    flattened_path: str | None = None
    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        out_file = out / f"{name}.flattened.json"
        out_file.write_text(json.dumps(flattened, indent=2) + "\n", encoding="utf-8")
        flattened_path = str(out_file)

    return {
        "preset_name": name,
        "base_preset": base_preset,
        "installed_paths": installed_paths,
        "flattened_path": flattened_path,
        "key_thermals": {
            "nozzle_temperature": flattened.get("nozzle_temperature"),
            "nozzle_temperature_initial_layer": flattened.get("nozzle_temperature_initial_layer"),
            "textured_plate_temp": flattened.get("textured_plate_temp"),
            "filament_max_volumetric_speed": flattened.get("filament_max_volumetric_speed"),
        },
    }


def _quantize_vertex(v: tuple[float, float, float]) -> tuple[int, int, int]:
    """Quantize vertex coordinates to a 0.01-micron grid for manifold edge matching."""
    return (round(v[0] * 100000), round(v[1] * 100000), round(v[2] * 100000))


def _parse_binary_stl(raw: bytes) -> list[tuple[tuple[float, float, float], ...]]:
    """Parse triangles from a binary STL buffer."""
    tri_count = struct.unpack("<I", raw[80:84])[0]
    expected_size = 84 + tri_count * 50
    if len(raw) < expected_size:
        raise ValueError(f"Truncated binary STL: expected {expected_size} bytes, got {len(raw)}")
    triangles: list[tuple[tuple[float, float, float], ...]] = []
    offset = 84
    for _ in range(tri_count):
        vals = struct.unpack_from("<12fH", raw, offset)
        triangles.append(
            (
                (vals[3], vals[4], vals[5]),
                (vals[6], vals[7], vals[8]),
                (vals[9], vals[10], vals[11]),
            )
        )
        offset += 50
    return triangles


def _parse_ascii_stl(text: str) -> list[tuple[tuple[float, float, float], ...]]:
    """Parse triangles from an ASCII STL string."""
    vertex_re = re.compile(
        r"vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+"
        r"([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+"
        r"([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)"
    )
    verts = [
        (float(m.group(1)), float(m.group(2)), float(m.group(3))) for m in vertex_re.finditer(text)
    ]
    if len(verts) % 3 != 0:
        raise ValueError(f"Invalid ASCII STL vertex count: {len(verts)}")
    return [(verts[i], verts[i + 1], verts[i + 2]) for i in range(0, len(verts), 3)]


def validate_stl(
    stl_path: Path | str,
    build_volume_mm: tuple[float, float, float] = A1_BUILD_VOLUME_MM,
) -> StlValidationResult:
    """Validate STL bounds, build-volume fit, and closed-manifold edge pairing."""
    path = Path(stl_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"STL file not found: {path}")
    raw = path.read_bytes()
    if len(raw) < 84:
        stl_format = "ascii"
        triangles = _parse_ascii_stl(raw.decode("utf-8", errors="replace"))
    else:
        tri_count = struct.unpack("<I", raw[80:84])[0]
        is_binary_size = len(raw) == 84 + tri_count * 50
        starts_solid = raw[:5].lower() == b"solid"
        if starts_solid and not is_binary_size:
            stl_format = "ascii"
            triangles = _parse_ascii_stl(raw.decode("utf-8", errors="replace"))
        else:
            stl_format = "binary"
            triangles = _parse_binary_stl(raw)

    if not triangles:
        raise ValueError(f"STL contains zero triangles: {path}")

    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    edge_counts: Counter[tuple[tuple[int, int, int], tuple[int, int, int]]] = Counter()
    degenerate = 0

    for v1, v2, v3 in triangles:
        for vx, vy, vz in (v1, v2, v3):
            min_x, max_x = min(min_x, vx), max(max_x, vx)
            min_y, max_y = min(min_y, vy), max(max_y, vy)
            min_z, max_z = min(min_z, vz), max(max_z, vz)
        q1, q2, q3 = _quantize_vertex(v1), _quantize_vertex(v2), _quantize_vertex(v3)
        if q1 in (q2, q3) or q2 == q3:
            degenerate += 1
            continue
        for a, b in ((q1, q2), (q2, q3), (q3, q1)):
            edge = (a, b) if a <= b else (b, a)
            edge_counts[edge] += 1

    size_x = round(max_x - min_x, 4)
    size_y = round(max_y - min_y, 4)
    size_z = round(max_z - min_z, 4)
    fits = (
        size_x <= build_volume_mm[0]
        and size_y <= build_volume_mm[1]
        and size_z <= build_volume_mm[2]
    )
    watertight = bool(edge_counts) and all(count == 2 for count in edge_counts.values())

    return StlValidationResult(
        path=str(path),
        format=stl_format,
        triangle_count=len(triangles),
        bounds_mm={"x": size_x, "y": size_y, "z": size_z},
        min_coords_mm=[round(min_x, 4), round(min_y, 4), round(min_z, 4)],
        max_coords_mm=[round(max_x, 4), round(max_y, 4), round(max_z, 4)],
        fits_build_volume=fits,
        is_watertight_manifold=watertight,
        degenerate_triangles=degenerate,
    )


def _format_seconds(seconds: int | None) -> str | None:
    """Format integer seconds into Hh Mm Ss."""
    if seconds is None:
        return None
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def inspect_3mf(threemf_path: Path | str) -> SliceMetrics:
    """Extract slice estimates, settings summary, and G-code nozzle/bed temps from a .3mf ZIP."""
    path = Path(threemf_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f".3mf file not found: {path}")

    prediction: int | None = None
    weight: float | None = None
    used_m: float | None = None
    layer_count: int | None = None
    support_used: bool | None = None
    nozzle_temps: list[int] = []
    bed_temps: list[int] = []
    settings_summary: dict[str, Any] = {}
    objects: list[str] = []

    with zipfile.ZipFile(path, "r") as zf:
        names = sorted(zf.namelist())
        objects = [n for n in names if n.startswith("3D/Objects/") and n.endswith(".model")]
        name_set = set(names)

        if "Metadata/slice_info.config" in name_set:
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
            for meta in root.findall(".//plate/metadata"):
                key = meta.attrib.get("key", "")
                val = meta.attrib.get("value", "")
                if key == "prediction" and val:
                    prediction = int(float(val))
                elif key == "weight" and val:
                    weight = float(val)
                elif key == "support_used" and val:
                    support_used = val.lower() in {"1", "true", "yes"}
            for fil in root.findall(".//plate/filament"):
                if fil.attrib.get("used_m"):
                    used_m = float(fil.attrib["used_m"])
                if weight is None and fil.attrib.get("used_g"):
                    weight = float(fil.attrib["used_g"])

        if "Metadata/project_settings.config" in name_set:
            try:
                proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
                for key in (
                    "printer_settings_id",
                    "print_settings_id",
                    "filament_settings_id",
                    "curr_bed_type",
                    "layer_height",
                    "sparse_infill_density",
                    "wall_loops",
                    "nozzle_temperature",
                    "nozzle_temperature_initial_layer",
                    "textured_plate_temp",
                    "hot_plate_temp",
                ):
                    if key in proj:
                        settings_summary[key] = proj[key]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass

        gcode_names = [n for n in names if n.startswith("Metadata/plate_") and n.endswith(".gcode")]
        for gname in gcode_names:
            gcode_text = zf.read(gname).decode("utf-8", errors="replace")
            if layer_count is None:
                m_layers = re.search(r";\s*total layer number:\s*(\d+)", gcode_text)
                if m_layers:
                    layer_count = int(m_layers.group(1))
            if weight is None:
                m_weight = re.search(r";\s*total filament weight \[g\]\s*:\s*([\d.]+)", gcode_text)
                if m_weight:
                    weight = float(m_weight.group(1))
            if used_m is None:
                m_len = re.search(r";\s*total filament length \[mm\]\s*:\s*([\d.]+)", gcode_text)
                if m_len:
                    used_m = round(float(m_len.group(1)) / 1000.0, 4)
            for line in gcode_text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith(";"):
                    continue
                m_nozzle = re.match(r"^(?:M104|M109)\s+(?:[A-Z]\d*\s+)*S(\d+(?:\.\d+)?)", stripped)
                if m_nozzle:
                    temp = int(round(float(m_nozzle.group(1))))
                    if temp > 0 and temp not in nozzle_temps:
                        nozzle_temps.append(temp)
                    continue
                m_bed = re.match(r"^(?:M140|M190)\s+(?:[A-Z]\d*\s+)*S(\d+(?:\.\d+)?)", stripped)
                if m_bed:
                    temp = int(round(float(m_bed.group(1))))
                    if temp > 0 and temp not in bed_temps:
                        bed_temps.append(temp)

    return SliceMetrics(
        threemf_path=str(path),
        prediction_seconds=prediction,
        prediction_formatted=_format_seconds(prediction),
        weight_grams=weight,
        filament_meters=used_m,
        layer_count=layer_count,
        support_used=support_used,
        nozzle_temps_c=nozzle_temps,
        bed_temps_c=bed_temps,
        project_settings_summary=settings_summary,
        objects=objects,
    )


def build_flattened_preset_bundle(
    output_dir: Path,
    appdata_dir: Path | str | None = None,
    machine_preset: str = DEFAULT_MACHINE_PRESET,
    process_preset: str = DEFAULT_PROCESS_PRESET,
    filament_preset: str = DEFAULT_FILAMENT_BASE,
    bed_type: str = DEFAULT_BED_TYPE,
    process_overrides: dict[str, Any] | None = None,
    filament_overrides: dict[str, Any] | None = None,
) -> tuple[Path, Path, Path]:
    """Write flattened machine, process, and filament JSON files for Bambu Studio CLI."""
    appdata = find_bambu_appdata(appdata_dir)
    system_dir = appdata / "system" / "BBL"
    user_dir = _active_user_dir(appdata)

    proc_ov = dict(process_overrides or {})
    proc_ov["curr_bed_type"] = bed_type

    fil_ov = dict(filament_overrides or {})
    if fil_ov:
        _validate_thermal_overrides(fil_ov)

    machine_data = resolve_preset_chain(machine_preset, "machine", system_dir, user_dir=user_dir)
    process_data = resolve_preset_chain(
        process_preset, "process", system_dir, user_dir=user_dir, overrides=proc_ov
    )
    filament_data = resolve_preset_chain(
        filament_preset, "filament", system_dir, user_dir=user_dir, overrides=fil_ov or None
    )

    presets_dir = output_dir / "presets"
    presets_dir.mkdir(parents=True, exist_ok=True)
    machine_path = presets_dir / "machine.json"
    process_path = presets_dir / "process.json"
    filament_path = presets_dir / "filament.json"
    machine_path.write_text(json.dumps(machine_data, indent=2) + "\n", encoding="utf-8")
    process_path.write_text(json.dumps(process_data, indent=2) + "\n", encoding="utf-8")
    filament_path.write_text(json.dumps(filament_data, indent=2) + "\n", encoding="utf-8")
    return machine_path, process_path, filament_path


def slice_model(
    input_paths: list[str | Path],
    output_dir: Path | str,
    machine_preset: str = DEFAULT_MACHINE_PRESET,
    process_preset: str = DEFAULT_PROCESS_PRESET,
    filament_preset: str = DEFAULT_FILAMENT_BASE,
    bed_type: str = DEFAULT_BED_TYPE,
    output_3mf_name: str | None = None,
    arrange: bool = False,
    orient: bool = False,
    repetitions: int = 1,
    process_overrides: dict[str, Any] | None = None,
    filament_overrides: dict[str, Any] | None = None,
    debug_level: int = 2,
    timeout_sec: int = 180,
    appdata_dir: Path | str | None = None,
    exe_path: Path | str | None = None,
) -> dict[str, Any]:
    """Validate STL inputs, flatten presets, slice headlessly via CLI, and verify output .3mf."""
    if not input_paths:
        raise ValueError("input_paths must contain at least one model file")

    resolved_inputs: list[Path] = []
    stl_validations: list[dict[str, Any]] = []
    for raw in input_paths:
        p = Path(raw).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Input model file does not exist: {p}")
        if p.suffix.lower() == ".stl":
            res = validate_stl(p)
            if not res.fits_build_volume:
                raise ValueError(
                    f"STL bounds {res.bounds_mm} exceed build volume {A1_BUILD_VOLUME_MM}: {p.name}"
                )
            stl_validations.append(asdict(res))
        resolved_inputs.append(p)

    exe = find_bambu_exe(exe_path)
    if not exe or not exe.is_file():
        raise FileNotFoundError("bambu-studio.exe not found; set BAMBU_STUDIO_EXE")

    out_resolved = Path(output_dir).resolve()
    out_resolved.mkdir(parents=True, exist_ok=True)
    machine_json, process_json, filament_json = build_flattened_preset_bundle(
        out_resolved,
        appdata_dir=appdata_dir,
        machine_preset=machine_preset,
        process_preset=process_preset,
        filament_preset=filament_preset,
        bed_type=bed_type,
        process_overrides=process_overrides,
        filament_overrides=filament_overrides,
    )

    out_name = output_3mf_name or f"{resolved_inputs[0].stem}.3mf"
    if not out_name.lower().endswith(".3mf"):
        out_name = f"{out_name}.3mf"
    threemf_path = out_resolved / out_name

    cmd: list[str] = [
        str(exe),
        "--load-settings",
        f"{machine_json};{process_json}",
        "--load-filaments",
        str(filament_json),
    ]
    if arrange:
        cmd.extend(["--arrange", "1"])
    if orient:
        cmd.extend(["--orient", "1"])
    if repetitions > 1:
        cmd.extend(["--repetitions", str(repetitions)])
    cmd.extend(
        [
            "--slice",
            "0",
            "--debug",
            str(debug_level),
            "--outputdir",
            str(out_resolved),
            "--export-3mf",
            threemf_path.name,
            *[str(p) for p in resolved_inputs],
        ]
    )

    proc = subprocess.run(
        cmd,
        cwd=str(out_resolved),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
        creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Bambu Studio CLI failed (exit={proc.returncode}):\n"
            f"CMD: {' '.join(cmd)}\nSTDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}"
        )
    if not threemf_path.is_file():
        raise FileNotFoundError(
            f"Bambu Studio CLI exited 0 but did not write expected .3mf: {threemf_path}"
        )

    metrics = inspect_3mf(threemf_path)
    report = {
        "machine_preset": machine_preset,
        "process_preset": process_preset,
        "filament_preset": filament_preset,
        "bed_type": bed_type,
        "stl_validations": stl_validations,
        "slice_metrics": asdict(metrics),
        "cli_command": cmd,
        "exit_code": proc.returncode,
        "stdout_tail": proc.stdout[-800:],
        "stderr_tail": proc.stderr[-800:],
        "manual_print_confirmation_required": True,
    }
    (out_resolved / "slice_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    return report


def open_in_bambu_studio(
    file_path: Path | str,
    exe_path: Path | str | None = None,
) -> dict[str, Any]:
    """Open a .3mf, .stl, .step, .stp, or .obj in Bambu Studio for manual operator review."""
    resolved = Path(file_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Target file does not exist: {resolved}")
    if resolved.suffix.lower() not in SUPPORTED_PROJECT_EXTS:
        allowed = sorted(SUPPORTED_PROJECT_EXTS)
        raise ValueError(f"Unsupported extension '{resolved.suffix}'; expected one of {allowed}")

    exe = find_bambu_exe(exe_path)
    if not exe or not exe.is_file():
        raise FileNotFoundError("bambu-studio.exe not found; set BAMBU_STUDIO_EXE")

    flags = DETACHED_PROCESS if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        [str(exe), str(resolved)],
        cwd=str(resolved.parent),
        creationflags=flags,
    )
    return {
        "opened": str(resolved),
        "pid": proc.pid,
        "manual_print_confirmation_required": True,
        "note": "Opened in Bambu Studio for visual review. Confirm 'Print plate' manually.",
    }
