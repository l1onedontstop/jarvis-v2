"""Desktop actuation + turn-scoped action recording helpers.

Used by:
- scripts/desktop_action.py (CLI invoked by Claude Code via Bash)
- jarvis helper methods for local replay / learning from a completed turn

All coordinates in actions use synchronized 0..1000 normalized coordinates.
Windows input is implemented with ctypes SendInput/keybd_event (no external
dependency). On other platforms a soft failure is returned.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Optional

import numpy as np

SAFE_ACTIONS = {"click", "double_click", "right_click", "type", "press", "open", "scroll"}
CLICK_ACTIONS = {"click", "double_click", "right_click"}

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(PROJECT_ROOT, "data", "action_runtime")
TURNS_DIR = os.path.join(RUNTIME_DIR, "turns")
FRAMES_DIR = os.path.join(RUNTIME_DIR, "frames")

# ── screen capture ────────────────────────────────────────────────

def capture_screen_rgb() -> Optional[np.ndarray]:
    try:
        from PIL import ImageGrab
        return np.asarray(ImageGrab.grab().convert("RGB"))
    except Exception:
        return None


def save_frame_png(image: np.ndarray, path: str) -> bool:
    try:
        from PIL import Image
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Image.fromarray(image).save(path)
        return True
    except Exception:
        return False


def load_frame_png(path: str) -> Optional[np.ndarray]:
    try:
        from PIL import Image
        return np.asarray(Image.open(path).convert("RGB"))
    except Exception:
        return None


# ── Windows input (ctypes) ────────────────────────────────────────

if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]

    _VK = {
        "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "cmd": 0x5B,
        "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
        "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
        "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
        "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
        "capslock": 0x14, "printscreen": 0x2C, "pause": 0x13,
    }
    for _c in "abcdefghijklmnopqrstuvwxyz":
        _VK[_c] = ord(_c.upper())
    for _c in "0123456789":
        _VK[_c] = ord(_c)

    def _send_input(inp: _INPUT) -> None:
        _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _key_event(vk: int, up: bool = False) -> None:
        inp = _INPUT()
        inp.type = 1  # INPUT_KEYBOARD
        inp.union.ki = _KEYBDINPUT(vk, 0, 2 if up else 0, 0, None)
        _send_input(inp)

    def _unicode_char(ch: str, up: bool = False) -> None:
        inp = _INPUT()
        inp.type = 1
        inp.union.ki = _KEYBDINPUT(0, ord(ch), 4 | (2 if up else 0), 0, None)
        _send_input(inp)


def _screen_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def parse_keys(combo: str) -> list[int]:
    names = [p.strip().lower() for p in re.split(r"[+\s]+", combo or "") if p.strip()]
    out = []
    if sys.platform == "win32":
        for n in names:
            if n in _VK:
                out.append(_VK[n])
    return out


def press_combo(combo: str) -> bool:
    if sys.platform != "win32":
        return False
    vks = parse_keys(combo)
    if not vks:
        return False
    _screen_dpi_aware()
    for vk in vks:
        _key_event(vk, up=False)
        time.sleep(0.012)
    for vk in reversed(vks):
        _key_event(vk, up=True)
        time.sleep(0.012)
    return True


def type_text(text: str) -> bool:
    if sys.platform != "win32":
        return False
    _screen_dpi_aware()
    for ch in text or "":
        if ch == "\n":
            _key_event(0x0D, False); time.sleep(0.02); _key_event(0x0D, True)
        elif ch == "\t":
            _key_event(0x09, False); time.sleep(0.02); _key_event(0x09, True)
        else:
            # UTF-16 code units (handles surrogate pairs)
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                unit = int.from_bytes(data[i:i + 2], "little")
                inp = _INPUT(); inp.type = 1
                inp.union.ki = _KEYBDINPUT(0, unit, 4, 0, None); _send_input(inp)
                time.sleep(0.006)
                inp = _INPUT(); inp.type = 1
                inp.union.ki = _KEYBDINPUT(0, unit, 4 | 2, 0, None); _send_input(inp)
                time.sleep(0.006)
    return True


def move_mouse_px(px: int, py: int) -> None:
    if sys.platform == "win32":
        _user32.SetCursorPos(int(px), int(py))


def mouse_click_px(px: int, py: int, action: str = "click") -> None:
    if sys.platform != "win32":
        raise RuntimeError("desktop input not implemented on this platform")
    _screen_dpi_aware()
    move_mouse_px(px, py)
    time.sleep(0.06)
    down, up = (0x0002, 0x0004) if action != "right_click" else (0x0008, 0x0010)
    count = 2 if action == "double_click" else 1
    for i in range(count):
        _user32.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.03)
        _user32.mouse_event(up, 0, 0, 0, 0)
        if i + 1 < count:
            time.sleep(0.055)
    time.sleep(0.03)


def mouse_scroll(dy: int) -> None:
    if sys.platform != "win32":
        raise RuntimeError("desktop input not implemented on this platform")
    _user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(-int(dy) & 0xFFFFFFFF).value, 0)


def open_target(target: str) -> bool:
    target = (target or "").strip()
    if not target:
        return False
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-a", target])
        else:
            subprocess.Popen(["xdg-open", target])
        return True
    except Exception:
        return False


# ── high-level action execution ───────────────────────────────────

def normalized_to_px(nx: float, ny: float, width: int, height: int) -> tuple[int, int]:
    return int(round(nx * width / 1000.0)), int(round(ny * height / 1000.0))


def execute_act(act: dict, screen_shape: Optional[tuple[int, ...]] = None) -> dict:
    """Execute one already-validated action dict; returns {'ok': bool, 'error': str}."""
    action = act.get("action")
    try:
        if action in CLICK_ACTIONS:
            shape = screen_shape
            if shape is None:
                img = capture_screen_rgb()
                if img is None:
                    return {"ok": False, "error": "screen capture unavailable"}
                shape = img.shape
            h, w = int(shape[0]), int(shape[1])
            px, py = normalized_to_px(float(act["x"]), float(act["y"]), w, h)
            mouse_click_px(px, py, action)
            return {"ok": True, "px": px, "py": py}
        if action == "type":
            return {"ok": type_text(str(act.get("text", "")))}
        if action == "press":
            return {"ok": press_combo(str(act.get("text", "")))}
        if action == "scroll":
            mouse_scroll(int(act.get("dy") or 0))
            return {"ok": True}
        if action == "open":
            return {"ok": open_target(str(act.get("text", "")))}
        if action == "wait":
            time.sleep(max(0.0, float(act.get("seconds") or 0.2)))
            return {"ok": True}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"unsupported action: {action}"}


# ── turn-scoped recording for later learning ─────────────────────

def _turn_file(turn_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(turn_id or ""))[:80]
    return os.path.join(TURNS_DIR, f"{safe}.json")


def load_turn_record(turn_id: str) -> Optional[dict]:
    try:
        with open(_turn_file(turn_id), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def append_turn_step(turn_id: str, command: str, act: dict, *, frame_path: str = "",
                     verified: Optional[bool] = None, elapsed_ms: float = 400.0) -> None:
    if not turn_id:
        return
    os.makedirs(TURNS_DIR, exist_ok=True)
    path = _turn_file(turn_id)
    rec = load_turn_record(turn_id) or {"turn_id": turn_id, "command": command or "", "steps": []}
    if command and not rec.get("command"):
        rec["command"] = command
    step = {"act": act, "frame_path": frame_path or "", "elapsed_ms": round(float(elapsed_ms), 1), "at": time.time()}
    if verified is not None:
        step["verified"] = bool(verified)
    rec["steps"].append(step)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, path)


def clear_turn_record(turn_id: str) -> None:
    try:
        os.remove(_turn_file(turn_id))
    except OSError:
        pass


def read_turn_context_from_env() -> tuple[str, str]:
    return (
        os.environ.get("JARVIS_TURN_ID", "").strip(),
        os.environ.get("JARVIS_VOICE_COMMAND", "").strip(),
    )
