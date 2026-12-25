"""User-takeover detection and per-turn stop flag ("hands off when the user steps in").

While a Jarvis voice turn is running, physical (non-injected) keyboard or
mouse input means the user is taking over: the current task must stop at once,
and later desktop_action CLI calls in the same turn refuse with
``user_takeover``. Input injected by Jarvis's own helpers (SendInput /
mouse_event from desktop_action.py) carries the INJECTED flag and is ignored.

``TakeoverDetector`` is pure and unit-tested; ``InputGuard`` installs
WH_KEYBOARD_LL / WH_MOUSE_LL hooks on a dedicated message-loop thread and
never swallows input (always calls CallNextHookEx).
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Callable, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_PROJECT_ROOT, "data", "action_runtime")
STOP_FLAG_NAME = "turn_stop.flag"
STOP_FLAG_MAX_AGE_S = 120.0
DOUBLE_ESC_WINDOW_S = 0.6

LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
VK_ESCAPE = 0x1B
_WM_KEYDOWN = (0x0100, 0x0104)
_WM_MOUSE_TAKEOVER = {
    0x0201,  # WM_LBUTTONDOWN
    0x0204,  # WM_RBUTTONDOWN
    0x0207,  # WM_MBUTTONDOWN
    0x020B,  # WM_XBUTTONDOWN
    0x020A,  # WM_MOUSEWHEEL
}

_WH_KEYBOARD_LL = 13
_WH_MOUSE_LL = 14
_WM_QUIT = 0x0012


class TakeoverDetector:
    """Pure state machine: physical input while armed → takeover reason."""

    def __init__(self, double_esc_window_s: float = DOUBLE_ESC_WINDOW_S):
        self.window = float(double_esc_window_s)
        self._last_esc: Optional[float] = None

    def reset(self) -> None:
        self._last_esc = None

    def feed_key(self, vk: int, injected: bool = False, now: Optional[float] = None) -> Optional[str]:
        if injected:
            return None
        t = time.monotonic() if now is None else float(now)
        if int(vk) == VK_ESCAPE:
            if self._last_esc is not None and (t - self._last_esc) <= self.window:
                self._last_esc = None
                return "double_escape"
            self._last_esc = t
            return "keyboard"
        self._last_esc = None
        return "keyboard"

    def feed_mouse(self, event: int, injected: bool = False, now: Optional[float] = None) -> Optional[str]:
        if injected:
            return None
        if int(event) in _WM_MOUSE_TAKEOVER:
            return "mouse"
        return None


# ── Per-turn stop flag shared with short-lived CLI processes ────────

def stop_flag_path() -> str:
    return os.path.join(RUNTIME_DIR, STOP_FLAG_NAME)


def signal_turn_stop(turn_id, reason: str, path: Optional[str] = None) -> str:
    target = path or stop_flag_path()
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = f"{target}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"turn_id": str(turn_id), "reason": str(reason), "ts": time.time()}, f)
        os.replace(tmp, target)
    except Exception:
        pass
    return target


def stop_reason_for_turn(turn_id, *, now: Optional[float] = None, path: Optional[str] = None) -> Optional[str]:
    if turn_id is None or str(turn_id) == "":
        return None
    try:
        with open(path or stop_flag_path(), encoding="utf-8") as f:
            data = json.load(f)
        if str(data.get("turn_id")) != str(turn_id):
            return None
        t = float(now if now is not None else time.time())
        if t - float(data.get("ts", 0.0)) > STOP_FLAG_MAX_AGE_S:
            return None
        return str(data.get("reason") or "takeover")
    except Exception:
        return None


def clear_turn_stop(turn_id=None, path: Optional[str] = None) -> None:
    target = path or stop_flag_path()
    try:
        if turn_id is not None:
            with open(target, encoding="utf-8") as f:
                data = json.load(f)
            if str(data.get("turn_id")) != str(turn_id):
                return
        os.remove(target)
    except Exception:
        pass


# ── Windows low-level hooks ─────────────────────────────────────────

class InputGuard:
    """Background thread: physical input during an armed turn → callback(reason, turn_id)."""

    def __init__(self):
        self._lock = threading.RLock()
        self._turn_id: Optional[str] = None
        self._cb: Optional[Callable[[str, str], None]] = None
        self._fired = False
        self._detector = TakeoverDetector()
        self._thread: Optional[threading.Thread] = None
        self._tid: Optional[int] = None
        self._ready = threading.Event()
        self.ok = False
        self.last_error = ""

    # -- control --
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self.ok
        if not _is_windows():
            self.last_error = "not windows"
            return False
        self._thread = threading.Thread(target=self._run, name="jarvis-input-guard", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)
        return self.ok

    def arm(self, turn_id, on_takeover: Callable[[str, str], None]) -> None:
        with self._lock:
            self._turn_id = str(turn_id)
            self._cb = on_takeover
            self._fired = False
            self._detector.reset()

    def disarm(self) -> None:
        with self._lock:
            self._turn_id = None
            self._cb = None
            self._fired = False
            self._detector.reset()

    def armed_turn(self) -> Optional[str]:
        with self._lock:
            return self._turn_id

    def _fire(self, reason: Optional[str]) -> None:
        if not reason:
            return
        with self._lock:
            if self._fired or self._turn_id is None or self._cb is None:
                return
            self._fired = True
            cb, turn_id = self._cb, self._turn_id
        try:
            cb(reason, turn_id)
        except Exception:
            pass

    # -- hook thread --
    def _run(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._tid = int(kernel32.GetCurrentThreadId())
            LRESULT = ctypes.c_ssize_t
            HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p)

            class POINT(ctypes.Structure):
                _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

            class KBDLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_void_p),
                ]

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("pt", POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p),
                ]

            user32.CallNextHookEx.restype = LRESULT
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p]

            def kb_proc(n_code, w_param, l_param):
                try:
                    if n_code >= 0 and int(w_param) in _WM_KEYDOWN and self.armed_turn() is not None:
                        kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        injected = bool(kb.flags & LLKHF_INJECTED)
                        self._fire(self._detector.feed_key(int(kb.vkCode), injected=injected))
                except Exception:
                    pass
                return user32.CallNextHookEx(None, n_code, w_param, l_param)

            def ms_proc(n_code, w_param, l_param):
                try:
                    if n_code >= 0 and self.armed_turn() is not None:
                        ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        injected = bool(ms.flags & LLMHF_INJECTED)
                        self._fire(self._detector.feed_mouse(int(w_param), injected=injected))
                except Exception:
                    pass
                return user32.CallNextHookEx(None, n_code, w_param, l_param)

            self._kb_proc = HOOKPROC(kb_proc)
            self._ms_proc = HOOKPROC(ms_proc)
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            hmod = kernel32.GetModuleHandleW(None)
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
            self._kb_hook = user32.SetWindowsHookExW(_WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
            self._ms_hook = user32.SetWindowsHookExW(_WH_MOUSE_LL, self._ms_proc, hmod, 0)
            if not self._kb_hook or not self._ms_hook:
                self.last_error = f"SetWindowsHookEx failed err={ctypes.get_last_error()}"
                self.ok = False
                self._ready.set()
                return
            self.ok = True
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.ok = False
            self._ready.set()
        finally:
            try:
                import ctypes

                for hook in (getattr(self, "_kb_hook", None), getattr(self, "_ms_hook", None)):
                    if hook:
                        ctypes.windll.user32.UnhookWindowsHookEx(ctypes.c_void_p(hook))
            except Exception:
                pass

    def stop(self) -> None:
        try:
            if self._tid:
                import ctypes

                for _ in range(3):
                    ctypes.windll.user32.PostThreadMessageW(self._tid, _WM_QUIT, 0, 0)
                    time.sleep(0.03)
        except Exception:
            pass


def _is_windows() -> bool:
    import sys

    return sys.platform == "win32"
