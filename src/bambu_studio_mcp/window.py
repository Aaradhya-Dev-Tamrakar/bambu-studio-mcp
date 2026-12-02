"""Live Bambu Studio window inspection & safe view switching (WinPilot + Win32 fallback)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal

SAFE_VIEW_TABS: dict[str, tuple[str, str]] = {
    "home": ("Home", "ctrl+1"),
    "prepare": ("Prepare", "ctrl+2"),
    "preview": ("Preview", "ctrl+3"),
    "device": ("Device", "ctrl+4"),
}

CREATE_NO_WINDOW = 0x08000000


def find_winpilot_python() -> Path | None:
    """Locate the WinPilot virtual environment Python executable if present."""
    override = os.environ.get("WINPILOT_PYTHON")
    root = os.environ.get("WINPILOT_ROOT")
    candidates = [Path(override)] if override else []
    if root:
        candidates.append(Path(root) / ".venv" / "Scripts" / "python.exe")
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def find_winpilot_root(winpilot_python: Path | None = None) -> Path | None:
    """Locate the WinPilot checkout from WINPILOT_ROOT or its venv Python path."""
    root_override = os.environ.get("WINPILOT_ROOT")
    if root_override:
        root = Path(root_override)
        return root if root.is_dir() else None
    python_path = winpilot_python or find_winpilot_python()
    if python_path:
        root = python_path.parent.parent.parent
        return root if root.is_dir() else None
    return None


def list_studio_windows() -> list[dict[str, Any]]:
    """Enumerate top-level visible Bambu Studio windows using Win32 EnumWindows."""
    if sys.platform != "win32":
        return []

    user32 = ctypes.windll.user32
    psapi = ctypes.windll.psapi
    kernel32 = ctypes.windll.kernel32
    windows: list[dict[str, Any]] = []

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        hproc = kernel32.OpenProcess(0x0410, False, pid.value)  # QUERY_INFORMATION | VM_READ
        if hproc:
            try:
                nbuf = ctypes.create_unicode_buffer(260)
                if psapi.GetModuleBaseNameW(hproc, None, nbuf, 260):
                    proc_name = nbuf.value
            finally:
                kernel32.CloseHandle(hproc)

        if "bambu-studio" in proc_name.lower() or "bambustudio" in title.lower():
            rect = ctypes.wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            windows.append(
                {
                    "hwnd": int(hwnd),
                    "pid": int(pid.value),
                    "process": proc_name,
                    "title": title,
                    "has_unsaved_changes": title.lstrip().startswith("*"),
                    "rect": [rect.left, rect.top, rect.right, rect.bottom],
                }
            )
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    return windows


def _select_window(
    windows: list[dict[str, Any]],
    pid: int | None = None,
    title_contains: str | None = None,
) -> dict[str, Any]:
    """Select one target window from enumerated Bambu Studio windows."""
    candidates = windows
    if pid is not None:
        candidates = [w for w in candidates if w["pid"] == pid]
    if title_contains:
        needle = title_contains.lower()
        candidates = [w for w in candidates if needle in w["title"].lower()]
    if not candidates:
        raise LookupError(
            f"No matching Bambu Studio window found (pid={pid}, title_contains={title_contains!r}, "
            f"open={[w['title'] for w in windows]})"
        )
    return candidates[0]


def inspect_studio_window(
    pid: int | None = None,
    title_contains: str | None = None,
    output_screenshot: str | Path | None = None,
    max_uia_depth: int = 5,
) -> dict[str, Any]:
    """Silently capture a live Bambu Studio window and extract UIA labels via WinPilot."""
    windows = list_studio_windows()
    target = _select_window(windows, pid=pid, title_contains=title_contains)

    if output_screenshot:
        shot_path = Path(output_screenshot).resolve()
        shot_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmp_dir = Path(tempfile.gettempdir()) / "bambu_studio_mcp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        shot_path = tmp_dir / f"bambu_win_{target['pid']}.png"

    winpilot_py = find_winpilot_python()
    winpilot_root = find_winpilot_root(winpilot_py)
    if winpilot_py and winpilot_root:
        script = (
            "import ctypes, json, sys\n"
            f"sys.path.insert(0, {repr(str(winpilot_root))})\n"
            "import win32gui, win32ui\n"
            "from PIL import Image\n"
            "from pywinauto import Desktop\n"
            f"hwnd = {target['hwnd']}\n"
            "l, t, r, b = win32gui.GetWindowRect(hwnd)\n"
            "w, h = max(1, r - l), max(1, b - t)\n"
            "hwndDC = win32gui.GetWindowDC(hwnd)\n"
            "mfcDC = win32ui.CreateDCFromHandle(hwndDC)\n"
            "saveDC = mfcDC.CreateCompatibleDC()\n"
            "bmp = win32ui.CreateBitmap()\n"
            "bmp.CreateCompatibleBitmap(mfcDC, w, h)\n"
            "saveDC.SelectObject(bmp)\n"
            "ctypes.windll.user32.PrintWindow(hwnd, saveDC.GetSafeHdc(), 2)\n"
            "bmpinfo = bmp.GetInfo()\n"
            "bmpstr = bmp.GetBitmapBits(True)\n"
            "sz = (bmpinfo['bmWidth'], bmpinfo['bmHeight'])\n"
            "img = Image.frombuffer('RGB', sz, bmpstr, 'raw', 'BGRX', 0, 1)\n"
            f"img.save({repr(str(shot_path))})\n"
            "win32gui.DeleteObject(bmp.GetHandle())\n"
            "saveDC.DeleteDC(); mfcDC.DeleteDC(); win32gui.ReleaseDC(hwnd, hwndDC)\n"
            "labels = []\n"
            "try:\n"
            "    root = Desktop(backend='uia').window(handle=hwnd)\n"
            f"    for elem in root.descendants(depth={int(max_uia_depth)}):\n"
            "        name = (elem.window_text() or '').strip()\n"
            "        ctype = elem.element_info.control_type\n"
            "        if name and len(labels) < 80:\n"
            "            labels.append({'type': ctype, 'name': name})\n"
            "except Exception as exc:\n"
            "    labels.append({'type': 'error', 'name': str(exc)})\n"
            "print(json.dumps({'screenshot': "
            f"{repr(str(shot_path))}, 'size': [w, h], 'uia_labels': labels}}))\n"
        )
        proc = subprocess.run(
            [str(winpilot_py), "-c", script],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
            creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            return {"window": target, **parsed}
        return {
            "window": target,
            "screenshot": str(shot_path) if shot_path.is_file() else None,
            "uia_labels": [],
            "warning": f"WinPilot inspection returned exit={proc.returncode}: {proc.stderr[-400:]}",
        }

    return {
        "window": target,
        "screenshot": None,
        "uia_labels": [],
        "warning": "WinPilot venv not found; returned Win32 window metadata only.",
    }


def switch_studio_tab(
    tab: Literal["home", "prepare", "preview", "device"],
    pid: int | None = None,
    title_contains: str | None = None,
) -> dict[str, Any]:
    """Safely switch Bambu Studio view tab (strictly whitelisted to home/prepare/preview/device)."""
    normalized = tab.strip().lower()
    if normalized not in SAFE_VIEW_TABS:
        raise ValueError(
            f"Refused unsafe or unknown tab {tab!r}; allowed tabs: {sorted(SAFE_VIEW_TABS)}"
        )

    windows = list_studio_windows()
    target = _select_window(windows, pid=pid, title_contains=title_contains)
    label, _hotkey = SAFE_VIEW_TABS[normalized]

    winpilot_py = find_winpilot_python()
    winpilot_root = find_winpilot_root(winpilot_py)
    if not winpilot_py or not winpilot_root:
        raise RuntimeError("WinPilot venv is required for UIA tab switching")

    script = (
        "import json, sys\n"
        f"sys.path.insert(0, {repr(str(winpilot_root))})\n"
        "from pywinauto import Desktop\n"
        "from winpilot.core.window import Window\n"
        f"hwnd = {target['hwnd']}\n"
        "win = Window(hwnd)\n"
        "win.focus()\n"
        "root = Desktop(backend='uia').window(handle=hwnd)\n"
        "clicked = False\n"
        f"target_label = {repr(label)}\n"
        "for elem in root.descendants(depth=6):\n"
        "    name = (elem.window_text() or '').strip()\n"
        "    if name.lower() == target_label.lower():\n"
        "        try:\n"
        "            elem.click_input()\n"
        "            clicked = True\n"
        "            break\n"
        "        except Exception:\n"
        "            pass\n"
        "print(json.dumps({'switched': clicked, 'tab': target_label}))\n"
    )
    proc = subprocess.run(
        [str(winpilot_py), "-c", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"Tab switch failed: {proc.stderr[-500:]}")
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    return {"window": target, **result}
