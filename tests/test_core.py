"""Unit tests for bambu_studio_mcp.core and bambu_studio_mcp.window."""

from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from bambu_studio_mcp import core, window


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _make_mock_appdata(tmp_path: Path) -> Path:
    appdata = tmp_path / "BambuStudio"
    conf = {
        "access_code": {"0123456789": "secret_code_never_return"},
        "app": {
            "version": "2.6.0.5",
            "region": "Global",
            "preset_folder": "999999",
            "curr_bed_type": "Textured PEI Plate",
        },
        "presets": {
            "machine": "Bambu Lab A1 0.4 nozzle",
            "process": "0.20mm Standard @BBL A1",
            "filaments": ["Generic TPU @BBL A1"],
        },
        "recent_projects": {"001": "demo.3mf"},
    }
    appdata.mkdir(parents=True, exist_ok=True)
    (appdata / "BambuStudio.conf").write_text(
        json.dumps(conf, indent=2) + "\n# MD5 checksum: ABCDEF0123456789\n",
        encoding="utf-8",
    )

    sys_dir = appdata / "system" / "BBL"
    _write_json(
        sys_dir / "machine" / "fdm_base.json",
        {"type": "machine", "name": "fdm_base", "gcode_flavor": "marlin"},
    )
    _write_json(
        sys_dir / "machine" / "start_gcode_inc.json",
        {"machine_start_gcode": "G28 ; home"},
    )
    _write_json(
        sys_dir / "machine" / "Bambu Lab A1 0.4 nozzle.json",
        {
            "type": "machine",
            "name": "Bambu Lab A1 0.4 nozzle",
            "inherits": "fdm_base",
            "include": ["start_gcode_inc"],
            "nozzle_diameter": ["0.4"],
        },
    )
    _write_json(
        sys_dir / "process" / "0.20mm Standard @BBL A1.json",
        {"type": "process", "name": "0.20mm Standard @BBL A1", "layer_height": "0.2"},
    )
    _write_json(
        sys_dir / "filament" / "fdm_tpu.json",
        {"type": "filament", "name": "fdm_tpu", "nozzle_temperature": ["240"]},
    )
    _write_json(
        sys_dir / "filament" / "Generic TPU @BBL A1.json",
        {
            "type": "filament",
            "name": "Generic TPU @BBL A1",
            "inherits": "fdm_tpu",
            "textured_plate_temp": ["45"],
        },
    )
    return appdata


def _write_cube_stl(path: Path, size: float = 10.0, binary: bool = True) -> None:
    verts = [
        (0.0, 0.0, 0.0),
        (size, 0.0, 0.0),
        (size, size, 0.0),
        (0.0, size, 0.0),
        (0.0, 0.0, size),
        (size, 0.0, size),
        (size, size, size),
        (0.0, size, size),
    ]
    faces = [
        (0, 2, 1),
        (0, 3, 2),
        (4, 5, 6),
        (4, 6, 7),
        (0, 1, 5),
        (0, 5, 4),
        (1, 2, 6),
        (1, 6, 5),
        (2, 3, 7),
        (2, 7, 6),
        (3, 0, 4),
        (3, 4, 7),
    ]
    if binary:
        buf = bytearray(b"cube".ljust(80, b"\x00") + struct.pack("<I", len(faces)))
        for i1, i2, i3 in faces:
            v1, v2, v3 = verts[i1], verts[i2], verts[i3]
            buf.extend(struct.pack("<12fH", 0.0, 0.0, 0.0, *v1, *v2, *v3, 0))
        path.write_bytes(bytes(buf))
    else:
        lines = ["solid cube"]
        for i1, i2, i3 in faces:
            lines.append("  facet normal 0 0 0")
            lines.append("    outer loop")
            for idx in (i1, i2, i3):
                x, y, z = verts[idx]
                lines.append(f"      vertex {x} {y} {z}")
            lines.append("    endloop")
            lines.append("  endfacet")
        lines.append("endsolid cube")
        path.write_text("\n".join(lines), encoding="utf-8")


def test_load_conf_and_redaction(tmp_path: Path) -> None:
    appdata = _make_mock_appdata(tmp_path)
    status = core.get_status(appdata_dir=appdata, exe_path=tmp_path / "missing.exe")
    assert status["conf_exists"] is True
    assert status["config_summary"]["preset_folder"] == "999999"
    assert "access_code" not in status["config_summary"]["non_sensitive_top_keys"]
    assert "secret_code_never_return" not in json.dumps(status)


def test_preset_flattening_and_bed_type(tmp_path: Path) -> None:
    appdata = _make_mock_appdata(tmp_path)
    out = tmp_path / "out"
    m_path, p_path, f_path = core.build_flattened_preset_bundle(
        out,
        appdata_dir=appdata,
        filament_overrides={"nozzle_temperature": ["220"]},
    )
    m = json.loads(m_path.read_text(encoding="utf-8"))
    p = json.loads(p_path.read_text(encoding="utf-8"))
    f = json.loads(f_path.read_text(encoding="utf-8"))
    assert m["machine_start_gcode"] == "G28 ; home"
    assert "inherits" not in m and "include" not in m
    assert p["curr_bed_type"] == "Textured PEI Plate"
    assert f["nozzle_temperature"] == ["220"]
    assert f["instantiation"] == "true"


def test_create_user_filament_preset_and_thermal_bounds(tmp_path: Path) -> None:
    appdata = _make_mock_appdata(tmp_path)
    res = core.create_user_filament_preset(
        name="Anycubic TPU Test",
        base_preset="Generic TPU @BBL A1",
        overrides={"nozzle_temperature": ["220"], "textured_plate_temp": ["45"]},
        install=True,
        output_dir=tmp_path / "cli_presets",
        appdata_dir=appdata,
    )
    assert len(res["installed_paths"]) == 2
    assert Path(res["installed_paths"][0]).is_file()
    assert Path(res["installed_paths"][1]).is_file()
    assert Path(res["flattened_path"]).is_file()

    with pytest.raises(ValueError, match="outside safe nozzle range"):
        core.create_user_filament_preset(
            name="BadTemp",
            overrides={"nozzle_temperature": ["400"]},
            appdata_dir=appdata,
        )


def test_validate_stl_watertight_and_oversized(tmp_path: Path) -> None:
    bin_stl = tmp_path / "cube_bin.stl"
    ascii_stl = tmp_path / "cube_ascii.stl"
    _write_cube_stl(bin_stl, size=20.0, binary=True)
    _write_cube_stl(ascii_stl, size=20.0, binary=False)

    res_bin = core.validate_stl(bin_stl)
    res_ascii = core.validate_stl(ascii_stl)
    assert res_bin.format == "binary"
    assert res_bin.is_watertight_manifold is True
    assert res_bin.fits_build_volume is True
    assert res_ascii.format == "ascii"
    assert res_ascii.is_watertight_manifold is True

    huge_stl = tmp_path / "huge.stl"
    _write_cube_stl(huge_stl, size=300.0, binary=True)
    res_huge = core.validate_stl(huge_stl)
    assert res_huge.fits_build_volume is False


def test_inspect_3mf_and_slice_cwd_isolation(tmp_path: Path) -> None:
    appdata = _make_mock_appdata(tmp_path)
    fake_exe = tmp_path / "bambu-studio.exe"
    fake_exe.write_bytes(b"MZ")
    stl_path = tmp_path / "part.stl"
    _write_cube_stl(stl_path, size=15.0, binary=True)
    out_dir = tmp_path / "slice_out"

    def _fake_run(cmd, cwd, **kwargs):
        assert Path(cwd) == out_dir.resolve()
        threemf = out_dir / "part.3mf"
        with zipfile.ZipFile(threemf, "w") as zf:
            zf.writestr("3D/Objects/part.model", "<model/>")
            zf.writestr(
                "Metadata/slice_info.config",
                "<config><plate>"
                "<metadata key='prediction' value='365'/>"
                "<metadata key='weight' value='4.2'/>"
                "<metadata key='support_used' value='false'/>"
                "<filament used_m='1.35'/>"
                "</plate></config>",
            )
            zf.writestr(
                "Metadata/project_settings.config",
                json.dumps({"curr_bed_type": "Textured PEI Plate", "layer_height": "0.2"}),
            )
            zf.writestr(
                "Metadata/plate_1.gcode",
                "; total layer number: 25\nM140 S45\nM109 S225\nM104 S220\n",
            )
        m = MagicMock()
        m.returncode = 0
        m.stdout = "ok"
        m.stderr = ""
        return m

    with patch("bambu_studio_mcp.core.subprocess.run", side_effect=_fake_run):
        report = core.slice_model(
            input_paths=[stl_path],
            output_dir=out_dir,
            appdata_dir=appdata,
            exe_path=fake_exe,
            arrange=True,
            orient=True,
        )
    metrics = report["slice_metrics"]
    assert metrics["prediction_formatted"] == "6m 5s"
    assert metrics["weight_grams"] == 4.2
    assert metrics["layer_count"] == 25
    assert metrics["nozzle_temps_c"] == [225, 220]
    assert metrics["bed_temps_c"] == [45]
    assert report["manual_print_confirmation_required"] is True


def test_switch_studio_tab_safety_whitelist() -> None:
    for forbidden in ("print", "print_plate", "send", "calibrate"):
        with pytest.raises(ValueError, match="Refused unsafe"):
            window.switch_studio_tab(forbidden)  # type: ignore[arg-type]


def test_find_winpilot_from_root_environment_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "winpilot"
    python_path = root / ".venv" / "Scripts" / "python.exe"
    python_path.parent.mkdir(parents=True)
    python_path.touch()
    monkeypatch.delenv("WINPILOT_PYTHON", raising=False)
    monkeypatch.setenv("WINPILOT_ROOT", str(root))

    assert window.find_winpilot_python() == python_path
    assert window.find_winpilot_root(python_path) == root


def test_find_winpilot_root_from_python_environment_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "winpilot"
    python_path = root / ".venv" / "Scripts" / "python.exe"
    python_path.parent.mkdir(parents=True)
    python_path.touch()
    monkeypatch.delenv("WINPILOT_ROOT", raising=False)
    monkeypatch.setenv("WINPILOT_PYTHON", str(python_path))

    assert window.find_winpilot_python() == python_path
    assert window.find_winpilot_root() == root
