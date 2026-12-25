"""Element-signature action memory — Tier 0 replay by control identity.

When a voice command is performed by clicking a UIA control (``desktop_action.py
click --ref N`` via Invoke/Toggle/Select/Expand), the mapping

    spoken command  ->  (exe, window class, role, name, automation id, element class, rel position)

is remembered. Next time the same command is spoken, ``replay_text`` probes the
live control tree of the matching window, finds the same control, and triggers
it through its own UIA pattern (no mouse movement, no pixel fingerprints), so
it survives window moves, resizes and DPI changes.

Safety rules:
- high-risk commands (safety_guard) and risky control names (发送/删除/支付…)
  are never remembered or replayed;
- disabled or password controls are never replayed;
- two failed replays delete the entry; anything uncertain falls back to brain.
"""

from __future__ import annotations

import json
import os
import time
from collections import OrderedDict
from typing import Any, Callable, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_PATH = os.path.join(_PROJECT_ROOT, "data", "action_memory", "element-memory.json")
MAX_ENTRIES = 200
_DESKTOP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
_MAX_WINDOWS_TO_TRY = 3


def command_key(text: str) -> str:
    """Normalized spoken command key (same rules as the pixel ActionCache)."""
    try:
        from text_normalize import normalize_command
        return normalize_command(text)
    except Exception:
        return ""


def build_signature(window: dict, element: dict) -> dict:
    """Identity of a control inside a window (independent of screen position)."""
    rect = list(element.get("rect") or [0, 0, 0, 0])
    wrect = list(window.get("rect") or [0, 0, 0, 0])
    ww = max(1.0, float(wrect[2] - wrect[0]))
    wh = max(1.0, float(wrect[3] - wrect[1]))
    cx = (float(rect[0]) + float(rect[2])) / 2.0
    cy = (float(rect[1]) + float(rect[3])) / 2.0
    return {
        "exe": str(window.get("exe") or "").lower(),
        "window_class": str(window.get("class_name") or ""),
        "role": str(element.get("role") or ""),
        "name": str(element.get("name") or ""),
        "automation_id": str(element.get("automation_id") or ""),
        "element_class": str(element.get("class_name") or ""),
        "rel": [round((cx - float(wrect[0])) / ww, 4), round((cy - float(wrect[1])) / wh, 4)],
    }


def element_matches(el: dict, sig: dict) -> bool:
    """Role/name/automation-id/class match (geometry checked separately)."""
    if str(el.get("role") or "") != str(sig.get("role") or ""):
        return False
    if str(el.get("name") or "") != str(sig.get("name") or ""):
        return False
    sig_aid = str(sig.get("automation_id") or "")
    if sig_aid and str(el.get("automation_id") or "") != sig_aid:
        return False
    sig_cls = str(sig.get("element_class") or "")
    if sig_cls and str(el.get("class_name") or "") != sig_cls:
        return False
    if not el.get("enabled", True) or el.get("password"):
        return False
    return True


def relative_distance(el: dict, window: dict, sig: dict) -> float:
    """Manhattan distance between current and remembered window-relative position."""
    try:
        rel = sig.get("rel") or [0.5, 0.5]
        rect = list(el.get("rect") or [0, 0, 0, 0])
        wrect = list(window.get("rect") or [0, 0, 0, 0])
        ww = max(1.0, float(wrect[2] - wrect[0]))
        wh = max(1.0, float(wrect[3] - wrect[1]))
        cx = ((float(rect[0]) + float(rect[2])) / 2.0 - float(wrect[0])) / ww
        cy = ((float(rect[1]) + float(rect[3])) / 2.0 - float(wrect[1])) / wh
        return abs(cx - float(rel[0])) + abs(cy - float(rel[1]))
    except Exception:
        return 1.0


def choose_candidate(elements: list[dict], window: dict, sig: dict) -> Optional[dict]:
    """Pick the matching control closest to its remembered relative position."""
    best = None
    best_dist = None
    for el in elements or []:
        if not element_matches(el, sig):
            continue
        dist = relative_distance(el, window, sig)
        if best is None or dist < best_dist:
            best, best_dist = el, dist
    return best


class ElementMemory:
    def __init__(self, file_path: Optional[str] = None, max_entries: int = MAX_ENTRIES):
        self.file_path = file_path
        self.max_entries = int(max_entries)
        self.entries: "OrderedDict[str, dict]" = OrderedDict()
        self._mtime = 0.0
        if file_path:
            self._load()

    def _load(self) -> None:
        try:
            with open(self.file_path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                loaded: "OrderedDict[str, dict]" = OrderedDict()
                for key, entry in raw.items():
                    if isinstance(entry, dict) and isinstance(entry.get("signature"), dict):
                        loaded[str(key)] = entry
                self.entries = loaded
            try:
                self._mtime = os.path.getmtime(self.file_path)
            except OSError:
                self._mtime = 0.0
        except Exception:
            pass

    def refresh(self) -> None:
        """Reload if another process (desktop_action.py) learned new entries."""
        if not self.file_path:
            return
        try:
            m = os.path.getmtime(self.file_path)
        except OSError:
            return
        if m != self._mtime:
            self._load()

    def flush(self) -> None:
        if not self.file_path:
            return
        try:
            os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
            tmp = f"{self.file_path}.tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.entries, f, ensure_ascii=False)
            os.replace(tmp, self.file_path)
            try:
                self._mtime = os.path.getmtime(self.file_path)
            except OSError:
                self._mtime = 0.0
        except Exception:
            pass

    def remember(self, text: str, window: dict, element: dict) -> bool:
        key = command_key(text)
        if not key:
            return False
        try:
            from safety_guard import is_high_risk_text
            if is_high_risk_text(text):
                return False
        except Exception:
            pass
        try:
            from uia_session import risky_element_reason
            if risky_element_reason(element):
                return False
        except Exception:
            pass
        sig = build_signature(window, element)
        if not sig["role"] or (not sig["name"] and not sig["automation_id"]):
            return False
        if not sig["exe"] and not sig["window_class"]:
            return False
        prev = self.entries.get(key)
        entry = {
            "command": (text or "").strip()[:120],
            "signature": sig,
            "hits": int((prev or {}).get("hits", 0)),
            "fails": 0,
            "ts": time.time(),
        }
        self.entries[key] = entry
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
        self.flush()
        return True

    def lookup(self, text: str) -> Optional[dict]:
        key = command_key(text)
        if not key:
            return None
        entry = self.entries.get(key)
        if entry is not None:
            self.entries.move_to_end(key)
        return entry

    def report(self, key: str, ok: bool) -> None:
        entry = self.entries.get(key)
        if entry is None:
            return
        if ok:
            entry["hits"] = int(entry.get("hits", 0)) + 1
            entry["fails"] = 0
            entry["ts"] = time.time()
        else:
            entry["fails"] = int(entry.get("fails", 0)) + 1
            if entry["fails"] >= 2:
                self.entries.pop(key, None)
        self.flush()

    def stats(self) -> dict:
        return {"entries": len(self.entries), "keys": list(self.entries.keys())}

    def clear(self) -> None:
        self.entries.clear()
        self.flush()


_default_memory: Optional[ElementMemory] = None


def default_memory(file_path: Optional[str] = None) -> ElementMemory:
    global _default_memory
    if _default_memory is None or (file_path and _default_memory.file_path != file_path):
        _default_memory = ElementMemory(file_path or DEFAULT_PATH)
    return _default_memory


def _is_desktop(w: dict) -> bool:
    return (w.get("class_name") or "") in _DESKTOP_CLASSES or w.get("title") == "Program Manager"


def candidate_windows(windows: list[dict], sig: dict) -> list[dict]:
    """Visible windows of the remembered app, foreground first, then z-order."""
    exe = str(sig.get("exe") or "").lower()
    wcls = str(sig.get("window_class") or "")
    out = []
    for w in windows or []:
        if _is_desktop(w):
            continue
        if exe and str(w.get("exe") or "").lower() != exe:
            continue
        if wcls and str(w.get("class_name") or "") != wcls:
            continue
        out.append(w)
    out.sort(key=lambda w: (0 if w.get("foreground") else 1))
    return out[:_MAX_WINDOWS_TO_TRY]


def replay_text(
    text: str,
    memory: Optional[ElementMemory] = None,
    *,
    windows_fn: Optional[Callable[[], list[dict]]] = None,
    probe_fn: Optional[Callable[..., dict]] = None,
    invoke_fn: Optional[Callable[[dict, Any], dict]] = None,
) -> dict:
    """Replay a remembered element action for ``text``.

    Returns {'ok': True, 'reply': '好的，先生。', 'method': ..., 'element': ...}
    or {'ok': False, 'reason': ...} without side effects.
    """
    memory = memory or default_memory()
    memory.refresh()
    entry = memory.lookup(text)
    if entry is None:
        return {"ok": False, "reason": "miss"}
    key = command_key(text)
    sig = entry.get("signature") or {}
    if not sig:
        return {"ok": False, "reason": "bad_entry"}
    try:
        from uia_session import risky_element_reason
        if risky_element_reason({"name": sig.get("name", "")}):
            return {"ok": False, "reason": "risky_control"}
    except Exception:
        pass
    if windows_fn is None or probe_fn is None or invoke_fn is None:
        import uia_actions
        import uia_session
        import uia_tree
        windows_fn = windows_fn or uia_tree.list_windows
        probe_fn = probe_fn or uia_tree.probe
        invoke_fn = invoke_fn or uia_actions.invoke_ref
    else:
        import uia_session
    try:
        windows = windows_fn()
    except Exception:
        windows = []
    candidates = candidate_windows(windows, sig)
    reason = "window_not_found"
    for win in candidates:
        try:
            res = probe_fn(hwnd=win["hwnd"], max_nodes=450, budget_s=1.5, max_elements=120)
        except Exception:
            reason = "probe_failed"
            continue
        elements = res.get("elements") or []
        probe_win = res.get("window") or win
        el = choose_candidate(elements, probe_win, sig)
        if el is None:
            reason = "element_not_found"
            continue
        obs = uia_session.build_observation(res)
        try:
            act = invoke_fn(obs, el.get("index"))
        except Exception as exc:  # noqa: BLE001
            act = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if act.get("ok"):
            memory.report(key, True)
            return {
                "ok": True,
                "reply": "好的，先生。",
                "method": act.get("method") or "uia",
                "element": uia_session.element_summary(el),
                "window": {"exe": probe_win.get("exe", ""), "title": probe_win.get("title", "")},
                "key": key,
            }
        err = str(act.get("error") or "invoke_failed")
        reason = err.split(":", 1)[0]
        # A control without a UIA pattern (or a failed pattern) is not replayable
        # by signature; stop and let the brain handle it in the foreground.
        break
    memory.report(key, False)
    return {"ok": False, "reason": reason, "key": key}
