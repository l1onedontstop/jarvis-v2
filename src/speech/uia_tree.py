"""Windows UI Automation control tree — read-only "eyes" for jarvis-v2.

Independently implemented (ideas only, no code copied from other projects).
Uses ``comtypes`` + the system ``UIAutomationCore.dll`` typelib to enumerate
the control view of a top-level window: names, roles, physical-pixel rects,
enabled/offscreen/password flags and the action patterns each control supports.

Design rules:
- **Read-only**: nothing here posts input, moves the mouse or reads values of
  password fields (no ValuePattern value is ever fetched).
- **Bounded**: node count, depth and wall-clock budget keep a probe fast and
  safe even on huge trees (browsers, Electron).
- **Pure filtering**: ``build_*``/``filter_elements``/``elements_to_annotate``
  are plain functions over dicts and unit-tested without COM.

Coordinates are physical screen pixels. Call ``ensure_dpi_aware()`` first so
screenshots (Pillow ImageGrab) and UIA rectangles share the same space.
"""

from __future__ import annotations

import ctypes
import re
import time
from typing import Any, Iterable, Optional

# ── UIA control type ids → short role names ────────────────────────

ROLE_BY_ID = {
    50000: "button",
    50001: "calendar",
    50002: "check_box",
    50003: "combo_box",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "list_item",
    50008: "list",
    50009: "menu",
    50010: "menu_bar",
    50011: "menu_item",
    50012: "progress_bar",
    50013: "radio_button",
    50014: "scroll_bar",
    50015: "slider",
    50016: "spinner",
    50017: "status_bar",
    50018: "tab",
    50019: "tab_item",
    50020: "text",
    50021: "tool_bar",
    50022: "tool_tip",
    50023: "tree",
    50024: "tree_item",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "data_grid",
    50029: "data_item",
    50030: "document",
    50031: "split_button",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "header_item",
    50036: "table",
    50037: "separator",
    50038: "semantic_zoom",
    50039: "app_bar",
}

# UIA pattern ids (name → id) used to tell what a control can do.
PATTERN_IDS = {
    "invoke": 10000,
    "selection": 10001,
    "value": 10002,
    "range_value": 10003,
    "scroll": 10004,
    "expand_collapse": 10005,
    "selection_item": 10010,
    "text": 10014,
    "toggle": 10015,
    "transform": 10016,
    "scroll_item": 10017,
}

# Roles a user can meaningfully point at / act on.
ACTIONABLE_ROLES = {
    "button", "check_box", "combo_box", "edit", "hyperlink", "list_item",
    "menu_item", "radio_button", "split_button", "tab_item", "tree_item",
    "data_item", "slider", "spinner", "thumb", "header_item",
}

# Patterns that make a generic role (custom/pane/…) actionable.
ACTION_PATTERNS = {"invoke", "toggle", "selection_item", "value", "expand_collapse"}

# Pure container roles; never useful to annotate unless they carry a pattern.
CONTAINER_ROLES = {
    "window", "pane", "group", "custom", "list", "table", "data_grid",
    "menu", "menu_bar", "tool_bar", "tree", "tab", "status_bar", "scroll_bar",
    "title_bar", "separator", "image", "text", "document",
}

_NAME_LIMIT = 60
_LABEL_LIMIT = 40
_CTRL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_WS = re.compile(r"\s+")


# ── Pure helpers (unit-tested without COM) ─────────────────────────

def clean_name(name: Any, limit: int = _NAME_LIMIT) -> str:
    """Collapse whitespace/control chars and cap length."""
    if not name:
        return ""
    text = _CTRL_CHARS.sub(" ", str(name))
    text = _WS.sub(" ", text).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def clamp_rect(rect: Iterable[float], bounds: Optional[Iterable[float]] = None) -> Optional[list[int]]:
    """Return integer [x0, y0, x1, y1] clipped to bounds, or None if empty."""
    try:
        x0, y0, x1, y1 = [float(v) for v in rect]
    except Exception:
        return None
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    if bounds is not None:
        bx0, by0, bx1, by1 = [float(v) for v in bounds]
        x0, y0 = max(x0, bx0), max(y0, by0)
        x1, y1 = min(x1, bx1), min(y1, by1)
    if x1 <= x0 or y1 <= y0:
        return None
    return [int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))]


def is_interactive(role: str, patterns: Iterable[str] = ()) -> bool:
    """Whether a control is something a user would aim at or act on."""
    pats = set(patterns or ())
    role = (role or "").lower()
    if role in ACTIONABLE_ROLES:
        return True
    if role == "document":
        # Rich edit surfaces (Notepad, Word, web editors) type like an edit
        # only when they expose the value pattern; otherwise they are containers.
        return "value" in pats
    if role in ("custom", "pane", "group"):
        # Named custom widgets sometimes expose an action pattern directly.
        return bool(pats & ACTION_PATTERNS)
    return False


def _priority(raw: dict) -> tuple:
    """Higher sorts first when capping: named, enabled, actionable controls."""
    pats = raw.get("patterns") or ()
    role = str(raw.get("role") or "")
    score = 0
    if raw.get("enabled", True):
        score += 4
    if raw.get("name"):
        score += 2
    if role in ACTIONABLE_ROLES:
        score += 2
    if is_interactive(role, pats):
        score += 2
    if raw.get("automation_id") or raw.get("class_name"):
        score += 1
    if raw.get("password"):
        score -= 1  # keep, but do not crowd out ordinary controls
    return (-score, raw.get("depth", 0))


def filter_elements(
    raw_elements: Iterable[dict],
    *,
    bounds: Optional[Iterable[float]] = None,
    max_elements: int = 80,
    min_width: int = 8,
    min_height: int = 8,
) -> list[dict]:
    """Clip, gate, de-duplicate, cap and number raw control records.

    Output items carry ``index`` (1-based reading order), ``rect`` in clipped
    physical pixels, ``role``/``name``/``patterns`` etc. Password fields are
    kept (you may focus/type into them) but never carry a value field.
    """
    seen: set[tuple] = set()
    kept: list[dict] = []
    for raw in raw_elements or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("offscreen"):
            continue
        role = str(raw.get("role") or "")
        pats = tuple(raw.get("patterns") or ())
        # Explorer/属性网格里的只读单元格也报成 edit（class_name=UIProperty），
        # 它们不是输入框，保留只会挤满控件表（实测资源管理器 66 个噪声项）。
        if role == "edit" and str(raw.get("class_name") or "").casefold() == "uiproperty":
            continue
        interactive = is_interactive(role, pats)
        if not interactive:
            continue
        rect = clamp_rect(raw.get("rect") or (), bounds)
        if rect is None:
            continue
        if rect[2] - rect[0] < min_width or rect[3] - rect[1] < min_height:
            continue
        name = clean_name(raw.get("name"))
        key = (role, name, tuple(rect))
        if key in seen:
            continue
        seen.add(key)
        item = {
            "index": 0,
            "role": role,
            "name": name,
            "rect": rect,
            "enabled": bool(raw.get("enabled", True)),
            "password": bool(raw.get("password", False)),
            "patterns": list(pats),
            "automation_id": clean_name(raw.get("automation_id"), 80),
            "class_name": clean_name(raw.get("class_name"), 80),
            "hwnd": int(raw.get("hwnd") or 0),
            "depth": int(raw.get("depth") or 0),
        }
        kept.append(item)

    if max_elements and len(kept) > max_elements:
        order = sorted(range(len(kept)), key=lambda i: (_priority(kept[i]), i))
        keep_idx = set(order[:max_elements])
        kept = [el for i, el in enumerate(kept) if i in keep_idx]

    # Reading order: top-to-bottom, then left-to-right.
    kept.sort(key=lambda el: (el["rect"][1], el["rect"][0], el["role"], el["name"]))
    for n, el in enumerate(kept, 1):
        el["index"] = n
    return kept


def element_label(el: dict) -> str:
    """Compact human label: role + quoted name (or automation_id)."""
    role = el.get("role") or "element"
    name = clean_name(el.get("name"), _LABEL_LIMIT)
    if not name:
        name = clean_name(el.get("automation_id") or "", _LABEL_LIMIT)
    return f'{role} "{name}"' if name else role


def elements_to_annotate(elements: Iterable[dict]) -> list[dict]:
    """Convert filtered elements to the dict format visual_annotate accepts."""
    out = []
    for el in elements or []:
        rect = el.get("rect")
        if not rect or len(rect) != 4:
            continue
        out.append({"box": list(rect), "label": element_label(el), "index": el.get("index")})
    return out


def role_counts(elements: Iterable[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for el in elements or []:
        role = el.get("role") or "?"
        counts[role] = counts.get(role, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def format_elements_table(elements: Iterable[dict]) -> str:
    """Plain text table: #N role "name" @rect [patterns] (for prompts/logs)."""
    lines = []
    for el in elements or []:
        x0, y0, x1, y1 = el["rect"]
        pats = ",".join(el.get("patterns") or ())
        flags = []
        if not el.get("enabled", True):
            flags.append("disabled")
        if el.get("password"):
            flags.append("password")
        extra = f" [{pats}]" if pats else ""
        fl = f" ({' '.join(flags)})" if flags else ""
        lines.append(f"#{el['index']} {element_label(el)} @{x0},{y0},{x1},{y1}{extra}{fl}")
    return "\n".join(lines)


def collect_texts(
    raw_elements: Iterable[dict],
    *,
    bounds: Optional[Iterable[float]] = None,
    max_texts: int = 40,
    limit: int = 80,
) -> list[str]:
    """Visible read-only text labels (e.g. calculator result "7") in reading order.

    Not numbered/actionable — for verifying what an action produced without
    asking the model to read pixels. Password fields and empty texts are skipped.
    """
    found: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for raw in raw_elements or []:
        if not isinstance(raw, dict):
            continue
        if str(raw.get("role") or "") != "text" or raw.get("offscreen") or raw.get("password"):
            continue
        text = clean_name(raw.get("name"), limit)
        if not text or text in seen:
            continue
        rect = clamp_rect(raw.get("rect") or (), bounds)
        if rect is None or rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
            continue
        seen.add(text)
        found.append((rect[1], rect[0], text))
    found.sort(key=lambda t: (t[0], t[1], t[2]))
    return [t[2] for t in found[: max(0, int(max_texts))]]


# ── Windows / COM layer (lazy, never imported by pure helpers) ─────

def ensure_dpi_aware() -> None:
    """Make this process per-monitor DPI aware so rects match screenshots."""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _uia():
    """Return (UIA module, IUIAutomation instance). Windows only."""
    if not sys_is_windows():  # pragma: no cover - platform guard
        raise RuntimeError("UI Automation is only available on Windows")
    ensure_dpi_aware()
    import comtypes.client

    try:
        import comtypes

        comtypes.CoInitialize()
    except Exception:
        pass
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as UIA

    uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    return UIA, uia


def sys_is_windows() -> bool:
    import sys

    return sys.platform == "win32"


def _primary_bounds() -> list[int]:
    u = ctypes.windll.user32
    return [0, 0, int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))]


def _window_exe(pid: int) -> str:
    try:
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                import os

                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return ""


def _is_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        # DWMWA_CLOAKED = 14
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return bool(cloaked.value)
    except Exception:
        return False


def list_windows() -> list[dict]:
    """Visible top-level windows in z-order (foreground first is flagged)."""
    if not sys_is_windows():
        return []
    ensure_dpi_aware()
    from ctypes import wintypes

    u = ctypes.windll.user32
    fg = int(u.GetForegroundWindow() or 0)
    out: list[dict] = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        h = int(hwnd)
        try:
            if not u.IsWindowVisible(h) or _is_cloaked(h):
                return True
            length = u.GetWindowTextLengthW(h)
            title_buf = ctypes.create_unicode_buffer(length + 1)
            u.GetWindowTextW(h, title_buf, length + 1)
            title = clean_name(title_buf.value, 80)
            if not title:
                return True
            rect = wintypes.RECT()
            if not u.GetWindowRect(h, ctypes.byref(rect)):
                return True
            w, hgt = rect.right - rect.left, rect.bottom - rect.top
            if w <= 0 or hgt <= 0:
                return True
            pid = wintypes.DWORD(0)
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            cls_buf = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(h, cls_buf, 256)
            exe = _window_exe(pid.value)
            out.append({
                "hwnd": h,
                "title": title,
                "class_name": cls_buf.value,
                "exe": exe,
                "pid": int(pid.value),
                "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                "foreground": h == fg,
                "minimized": bool(u.IsIconic(h)),
            })
        except Exception:
            pass
        return True

    u.EnumWindows(EnumProc(_cb), 0)
    return out


def _rect_of(el: Any) -> Optional[list[float]]:
    try:
        r = el.CurrentBoundingRectangle
        return [float(r.left), float(r.top), float(r.right), float(r.bottom)]
    except Exception:
        return None


def _available_patterns(el: Any) -> list[str]:
    """Names of UIA patterns the control supports.

    ``GetCurrentPattern`` always returns a wrapper; an unsupported pattern is
    a null pointer (falsy), not None.
    """
    pats = []
    for name, pid in PATTERN_IDS.items():
        try:
            pat = el.GetCurrentPattern(pid)
            if pat:
                pats.append(name)
        except Exception:
            continue
    return pats


# Roles worth probing for patterns; pure layout containers skip the COM calls.
_PATTERN_ROLES = ACTIONABLE_ROLES | {"document", "custom", "pane", "group"}


def _record(el: Any, depth: int, want_patterns: bool = True) -> Optional[dict]:
    try:
        ctype = int(el.CurrentControlType)
    except Exception:
        return None
    role = ROLE_BY_ID.get(ctype, f"type_{ctype}")
    try:
        name = el.CurrentName
    except Exception:
        name = ""
    name = clean_name(name)
    try:
        offscreen = bool(el.CurrentIsOffscreen)
    except Exception:
        offscreen = False
    try:
        enabled = bool(el.CurrentIsEnabled)
    except Exception:
        enabled = True
    try:
        password = bool(el.CurrentIsPassword)
    except Exception:
        password = False
    try:
        auto_id = el.CurrentAutomationId or ""
    except Exception:
        auto_id = ""
    try:
        cls = el.CurrentClassName or ""
    except Exception:
        cls = ""
    try:
        hwnd = int(el.CurrentNativeWindowHandle or 0)
    except Exception:
        hwnd = 0
    rect = _rect_of(el) or [0, 0, 0, 0]
    patterns: list[str] = []
    if want_patterns and not offscreen and role in _PATTERN_ROLES:
        patterns = _available_patterns(el)
    return {
        "role": role,
        "name": name,
        "rect": rect,
        "offscreen": offscreen,
        "enabled": enabled,
        "password": password,
        "automation_id": auto_id,
        "class_name": cls,
        "hwnd": hwnd,
        "depth": depth,
        "patterns": patterns,
    }


def probe_handle(
    hwnd: int,
    *,
    max_nodes: int = 500,
    max_depth: int = 10,
    budget_s: float = 1.5,
    max_elements: int = 80,
    bounds: Optional[Iterable[float]] = None,
) -> dict:
    """Walk the control tree under ``hwnd`` and return filtered elements."""
    t0 = time.monotonic()
    deadline = t0 + float(budget_s)
    UIA, uia = _uia()
    root = uia.ElementFromHandle(int(hwnd))
    if root is None:
        raise RuntimeError(f"no UIA element for hwnd {hwnd}")
    walker = uia.ControlViewWalker
    raw: list[dict] = []
    visited = 0
    truncated = False

    def _visit(el: Any, depth: int) -> None:
        nonlocal visited, truncated
        if visited >= max_nodes or time.monotonic() > deadline:
            truncated = True
            return
        visited += 1
        try:
            rec = _record(el, depth, want_patterns=(depth <= 6))
        except Exception:
            rec = None
        if rec is not None:
            raw.append(rec)
        if depth >= max_depth:
            return
        try:
            child = walker.GetFirstChildElement(el)
        except Exception:
            child = None
        while child is not None:
            _visit(child, depth + 1)
            if visited >= max_nodes or time.monotonic() > deadline:
                truncated = True
                return
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                break

    _visit(root, 0)
    clip = bounds if bounds is not None else _primary_bounds()
    elements = filter_elements(raw, bounds=clip, max_elements=max_elements)
    texts = collect_texts(raw, bounds=clip)
    return {
        "hwnd": int(hwnd),
        "elements": elements,
        "texts": texts,
        "stats": {
            "nodes_visited": visited,
            "raw_controls": len(raw),
            "kept_elements": len(elements),
            "texts": len(texts),
            "truncated": truncated,
            "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
            "role_counts": role_counts(elements),
        },
    }


_DESKTOP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def _is_desktop_window(win: dict) -> bool:
    return (win.get("class_name") or "") in _DESKTOP_CLASSES or win.get("title") == "Program Manager"


def resolve_window(
    *,
    hwnd: Optional[int] = None,
    pid: Optional[int] = None,
    app: Optional[str] = None,
    title: Optional[str] = None,
) -> dict:
    """Find one top-level window by hwnd, pid, exe name or title substring.

    With no selector: the visible foreground window; if the OS reports the
    foreground as a hidden helper window (common for background browser
    processes), the topmost visible non-desktop window in z-order.
    """
    windows = list_windows()
    if hwnd:
        for w in windows:
            if w["hwnd"] == int(hwnd):
                return w
        return {"hwnd": int(hwnd), "title": "", "exe": "", "pid": 0, "rect": [], "foreground": False}
    if pid:
        cands = [w for w in windows if w["pid"] == int(pid)]
    elif app:
        needle = app.lower().strip()
        if needle.endswith(".exe"):
            needle = needle[:-4]
        cands = [w for w in windows if (w["exe"] or "").lower() in (needle, needle + ".exe")]
    elif title:
        needle = title.lower().strip()
        cands = [w for w in windows if needle in (w["title"] or "").lower()]
    else:
        fg = [w for w in windows if w["foreground"]]
        if fg:
            return fg[0]
        cands = [w for w in windows if not _is_desktop_window(w)]
        if not cands:
            raise RuntimeError("no foreground window")
    if not cands:
        raise RuntimeError(f"no window matched (hwnd={hwnd}, pid={pid}, app={app!r}, title={title!r})")
    return cands[0]


def probe(
    *,
    hwnd: Optional[int] = None,
    pid: Optional[int] = None,
    app: Optional[str] = None,
    title: Optional[str] = None,
    max_nodes: int = 500,
    max_depth: int = 10,
    budget_s: float = 1.5,
    max_elements: int = 80,
) -> dict:
    """Resolve a target window and return its element table + window info."""
    win = resolve_window(hwnd=hwnd, pid=pid, app=app, title=title)
    bounds = _primary_bounds()
    res = probe_handle(
        win["hwnd"],
        max_nodes=max_nodes,
        max_depth=max_depth,
        budget_s=budget_s,
        max_elements=max_elements,
        bounds=bounds,
    )
    res["window"] = win
    return res
