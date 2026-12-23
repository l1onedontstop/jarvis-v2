"""Observation store + freshness / target / risk checks for UIA element refs.

``desktop_action.py see`` writes the latest numbered control table to disk;
later calls (``click --ref N``, ``type --ref N``) load it and must prove:

- the observation is fresh (default max age 15 s, env ``JARVIS_UIA_MAX_AGE``);
- the referenced element exists and is enabled;
- the target window is still alive with the same pid;
- the click point still belongs to the target process (no foreign window on top);
- risky control names (发送/删除/支付…) were confirmed in this voice turn.

Pure functions over dicts keep this unit-testable without COM or a screen.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_PROJECT_ROOT, "data", "action_runtime")
# StarDive uses 5 s for its persistent in-process realtime view. Here every
# action is a fresh CLI process (~1 s startup), so 15 s keeps see -> click ->
# click practical; the element is still re-located in the live tree before
# acting, so an old reference can never hit a control that moved away.
DEFAULT_MAX_AGE_S = 15.0


def _max_age(max_age_s: Optional[float] = None) -> float:
    if max_age_s is not None:
        return float(max_age_s)
    try:
        return float(os.environ.get("JARVIS_UIA_MAX_AGE", DEFAULT_MAX_AGE_S))
    except Exception:
        return DEFAULT_MAX_AGE_S


def observation_path() -> str:
    return os.path.join(RUNTIME_DIR, "uia_observation.json")


def build_observation(probe_result: dict, *, now: Optional[float] = None) -> dict:
    """Turn a ``uia_tree.probe`` result into a storable observation."""
    win = probe_result.get("window") or {}
    return {
        "version": 1,
        "observed_at": float(now if now is not None else time.time()),
        "hwnd": int(win.get("hwnd") or probe_result.get("hwnd") or 0),
        "pid": int(win.get("pid") or 0),
        "exe": win.get("exe") or "",
        "title": win.get("title") or "",
        "class_name": win.get("class_name") or "",
        "rect": list(win.get("rect") or []),
        "elements": list(probe_result.get("elements") or []),
    }


def save_observation(obs: dict, path: Optional[str] = None) -> str:
    target = path or observation_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = f"{target}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obs, f, ensure_ascii=False)
    os.replace(tmp, target)
    return target


def load_observation(path: Optional[str] = None) -> Optional[dict]:
    try:
        with open(path or observation_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("elements"), list):
            return data
    except Exception:
        pass
    return None


def normalize_ref(ref: Any) -> Optional[int]:
    """Accept 3, "3", "#3" → 3; anything else → None."""
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return ref if ref > 0 else None
    text = str(ref or "").strip().lstrip("#").strip()
    if text.isdigit():
        n = int(text)
        return n if n > 0 else None
    return None


def parse_ref_list(text: Any, *, max_refs: int = 12) -> list[int]:
    """Parse "5, 26 #32" / "#5 26" into [5, 26, 32]; raises ValueError if bad."""
    raw = str(text or "").replace("，", ",").replace(";", ",").replace(" ", ",")
    refs: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        n = normalize_ref(part)
        if n is None:
            raise ValueError(f"invalid_ref: {part!r}")
        refs.append(n)
    if not refs:
        raise ValueError("empty_refs")
    if len(refs) > max_refs:
        raise ValueError(f"too_many_refs (max {max_refs})")
    return refs


def observation_age(obs: Optional[dict], now: Optional[float] = None) -> Optional[float]:
    if not obs:
        return None
    try:
        return max(0.0, float(now if now is not None else time.time()) - float(obs["observed_at"]))
    except Exception:
        return None


def is_fresh(obs: Optional[dict], max_age_s: Optional[float] = None, now: Optional[float] = None) -> bool:
    age = observation_age(obs, now=now)
    return age is not None and age <= _max_age(max_age_s)


def find_by_ref(obs: dict, ref: Any) -> Optional[dict]:
    n = normalize_ref(ref)
    if n is None:
        return None
    for el in obs.get("elements") or []:
        if int(el.get("index") or 0) == n:
            return el
    return None


def resolve_ref(
    obs: Optional[dict],
    ref: Any,
    *,
    max_age_s: Optional[float] = None,
    now: Optional[float] = None,
) -> tuple[Optional[dict], Optional[str]]:
    """Return (element, None) or (None, error_code)."""
    if not obs:
        return None, "no_observation"
    if not is_fresh(obs, max_age_s=max_age_s, now=now):
        return None, "stale_observation"
    el = find_by_ref(obs, ref)
    if el is None:
        return None, "unknown_element"
    if not el.get("enabled", True):
        return None, "disabled_element"
    return el, None


def element_summary(el: dict) -> dict:
    """Compact public copy of an element record."""
    return {
        "index": el.get("index"),
        "role": el.get("role", ""),
        "name": el.get("name", ""),
        "rect": list(el.get("rect") or []),
        "enabled": bool(el.get("enabled", True)),
        "password": bool(el.get("password", False)),
        "patterns": list(el.get("patterns") or []),
    }


def element_center(el: dict) -> tuple[int, int]:
    x0, y0, x1, y1 = [int(v) for v in (el.get("rect") or [0, 0, 0, 0])]
    return (x0 + x1) // 2, (y0 + y1) // 2


# ── Risk floor on control names (mistake-proofing for model-chosen clicks) ──

_RISKY_NAME_STEMS = (
    "删除", "清空", "移除", "卸载", "格式化", "注销", "退出登录", "改密码", "重置",
    "发送", "提交", "发布", "分享", "支付", "付款", "购买", "下单", "结账", "转账",
    "提现", "充值", "安装", "授权", "同意协议", "确认支付", "立即支付", "立即购买",
    "delete", "remove", "erase", "uninstall", "format", "send", "submit", "publish",
    "post", "share", "pay", "payment", "purchase", "buy", "checkout", "transfer",
    "install", "agree", "confirm payment", "place order",
)


def risky_element_reason(el: dict) -> str:
    """Return the risky stem found in an element's name, or '' if benign."""
    text = str(el.get("name") or "").strip()
    if not text:
        return ""
    low = text.lower()
    for stem in _RISKY_NAME_STEMS:
        if stem.isascii():
            # word-ish boundary for latin stems
            if re.search(r"(?<![a-z])" + re.escape(stem) + r"(?![a-z])", low):
                return stem
        elif stem in text:
            return stem
    return ""


def risk_confirmed_in_turn(environ: Optional[dict] = None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get("JARVIS_RISK_CONFIRMED", "")).strip().lower() in ("1", "true", "yes")


def confirmation_error(el: dict, environ: Optional[dict] = None) -> Optional[str]:
    """If acting on this element needs a fresh user confirmation, describe why."""
    reason = risky_element_reason(el)
    if not reason:
        return None
    if risk_confirmed_in_turn(environ):
        return None
    return f"needs_confirmation: control name contains {reason!r}; ask the user first"


# ── Windows liveness / hit-testing (ctypes, no input side effects) ──

def window_alive(hwnd: int, pid: Optional[int] = None) -> bool:
    """True if hwnd is a live, non-minimized window (and same pid if given)."""
    try:
        import ctypes
        from ctypes import wintypes

        u = ctypes.windll.user32
        h = int(hwnd)
        if not h or not u.IsWindow(h):
            return False
        if u.IsIconic(h):
            return False
        if pid:
            got = wintypes.DWORD(0)
            u.GetWindowThreadProcessId(h, ctypes.byref(got))
            if int(got.value) != int(pid):
                return False
        return True
    except Exception:
        return False


def pid_at_point(x: int, y: int) -> int:
    """Process id of the root window under a screen point (0 if none)."""
    try:
        import ctypes
        from ctypes import wintypes

        u = ctypes.windll.user32

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        pt = POINT(int(x), int(y))
        hwnd_pt = u.WindowFromPoint(pt)
        if not hwnd_pt:
            return 0
        root = u.GetAncestor(hwnd_pt, 2) or hwnd_pt  # GA_ROOT
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(root, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def point_hits_target(pid: int, x: int, y: int) -> bool:
    """True when the topmost window at (x, y) belongs to the target process.

    Same-pid popups/menus/dialogs count as the target; another app covering
    the point does not.
    """
    if not pid:
        return False
    return pid_at_point(x, y) == int(pid)
