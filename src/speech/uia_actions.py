"""Element-level actions through Windows UI Automation (jarvis-v2 "hands").

Independently implemented. Given a fresh observation (see ``uia_session``)
these helpers re-locate the referenced control in the live tree and try the
control's own UIA pattern first:

- ``invoke_ref``: Invoke (buttons, hyperlinks, menu items) → Toggle
  (check boxes) → SelectionItem.Select (tabs, list/radio/tree items) →
  ExpandCollapse.Expand (combo boxes / split buttons). If the control exposes
  no suitable pattern the caller may fall back to a verified coordinate click.
- ``set_value_ref``: ValuePattern.SetValue for plain text fields, with a
  read-back comparison (never for password fields).

Nothing here touches the mouse or keyboard; those fallbacks live in the CLI.
"""

from __future__ import annotations

import time
from typing import Any, Optional

import uia_tree
import uia_session

_FIND_MAX_NODES = 800
_FIND_BUDGET_S = 1.8
_GEOMETRY_TOLERANCE_PX = 24


def _center(rect) -> tuple[float, float]:
    x0, y0, x1, y1 = [float(v) for v in rect]
    return (x0 + x1) / 2.0, (y0 + y1) / 2.0


def _match_score(rec: dict, target: dict) -> Optional[int]:
    """Higher is better; None when the record cannot be the target."""
    if str(rec.get("role") or "") != str(target.get("role") or ""):
        return None
    t_name = str(target.get("name") or "")
    r_name = str(rec.get("name") or "")
    if t_name != r_name:
        return None
    ta = str(target.get("automation_id") or "")
    ra = str(rec.get("automation_id") or "")
    if ta and ra and ta != ra:
        return None
    rr = rec.get("rect") or [0, 0, 0, 0]
    tr = target.get("rect") or [0, 0, 0, 0]
    rc, tc = _center(rr), _center(tr)
    dist = abs(rc[0] - tc[0]) + abs(rc[1] - tc[1])
    if dist > _GEOMETRY_TOLERANCE_PX:
        return None
    score = 100
    if ta and ra and ta == ra:
        score += 20
    if target.get("class_name") and rec.get("class_name") == target.get("class_name"):
        score += 5
    if tuple(rr) == tuple(tr):
        score += 10
    score -= int(dist)
    return score


def find_element(
    root: Any,
    walker: Any,
    target: dict,
    *,
    max_nodes: int = _FIND_MAX_NODES,
    budget_s: float = _FIND_BUDGET_S,
) -> tuple[Optional[Any], Optional[dict]]:
    """Re-locate ``target`` (a saved element record) in the live control tree."""
    deadline = time.monotonic() + float(budget_s)
    visited = 0
    best: list = [None, None, -10**9]

    def _visit(el: Any, depth: int) -> None:
        nonlocal visited
        if visited >= max_nodes or time.monotonic() > deadline:
            return
        visited += 1
        try:
            rec = uia_tree._record(el, depth, want_patterns=True)
        except Exception:
            rec = None
        if rec is not None:
            score = _match_score(rec, target)
            if score is not None and score > best[2]:
                best[0], best[1], best[2] = el, rec, score
                return  # cannot do better deeper under an identical control
        if depth >= 10:
            return
        try:
            child = walker.GetFirstChildElement(el)
        except Exception:
            child = None
        while child is not None:
            _visit(child, depth + 1)
            if visited >= max_nodes or time.monotonic() > deadline:
                return
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                break

    _visit(root, 0)
    return best[0], best[1]


def _open_target(obs: dict):
    """Return (UIA, uia, root, walker) for the observed window, or raise."""
    if not uia_session.window_alive(obs.get("hwnd") or 0, obs.get("pid") or None):
        raise LookupError("window_gone")
    UIA, uia = uia_tree._uia()
    root = uia.ElementFromHandle(int(obs["hwnd"]))
    if root is None:
        raise LookupError("window_gone")
    return UIA, uia, root, uia.ControlViewWalker


def _locate(obs: dict, ref: Any):
    el_target, err = uia_session.resolve_ref(obs, ref)
    if err:
        return None, None, None, err
    try:
        UIA, _uia, root, walker = _open_target(obs)
    except LookupError as exc:
        return None, None, el_target, str(exc) or "window_gone"
    except Exception:
        return None, None, el_target, "uia_unavailable"
    found, rec = find_element(root, walker, el_target)
    if found is None or rec is None:
        return None, None, el_target, "element_not_found"
    return (UIA, found, rec), _uia, el_target, None


def _get_pattern(UIA: Any, el: Any, pattern_name: str):
    pat = el.GetCurrentPattern(uia_tree.PATTERN_IDS[pattern_name])
    if not pat:
        raise LookupError(f"no_{pattern_name}_pattern")
    iface_name = {
        "invoke": "IUIAutomationInvokePattern",
        "toggle": "IUIAutomationTogglePattern",
        "selection_item": "IUIAutomationSelectionItemPattern",
        "expand_collapse": "IUIAutomationExpandCollapsePattern",
        "value": "IUIAutomationValuePattern",
    }[pattern_name]
    iface = getattr(UIA, iface_name)
    return pat.QueryInterface(iface)


def invoke_ref(obs: dict, ref: Any) -> dict:
    """Activate a control through its own UIA pattern (no mouse/keyboard)."""
    located, _uia, el_target, err = _locate(obs, ref)
    if err:
        return {"ok": False, "error": err, "element": uia_session.element_summary(el_target) if el_target else None}
    UIA, el, rec = located
    role = str(rec.get("role") or "")
    pats = set(rec.get("patterns") or ())
    attempts: list[tuple[str, str]] = []
    if "invoke" in pats:
        attempts.append(("invoke", "Invoke"))
    if role == "check_box" and "toggle" in pats:
        attempts.append(("toggle", "Toggle"))
    if "selection_item" in pats and role in ("tab_item", "list_item", "radio_button", "tree_item"):
        attempts.append(("selection_item", "Select"))
    if "expand_collapse" in pats and not attempts:
        attempts.append(("expand_collapse", "Expand"))
    if "toggle" in pats and role != "check_box":
        attempts.append(("toggle", "Toggle"))
    if not attempts:
        return {"ok": False, "error": "no_uia_pattern", "element": uia_session.element_summary(el_target)}
    last_err = "pattern_failed"
    for pat_name, method_name in attempts:
        try:
            iface = _get_pattern(UIA, el, pat_name)
            getattr(iface, method_name)()
            return {
                "ok": True,
                "dispatched": True,
                "method": f"uia.{pat_name}",
                "element": uia_session.element_summary(el_target),
            }
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            continue
    return {"ok": False, "error": f"pattern_failed: {last_err}", "element": uia_session.element_summary(el_target)}


def set_value_ref(obs: dict, ref: Any, text: str) -> dict:
    """Write ``text`` into a plain text/edit control via ValuePattern."""
    located, _uia, el_target, err = _locate(obs, ref)
    if err:
        return {"ok": False, "error": err, "element": uia_session.element_summary(el_target) if el_target else None}
    if el_target.get("password"):
        return {"ok": False, "error": "password_field", "element": uia_session.element_summary(el_target)}
    UIA, el, rec = located
    pats = set(rec.get("patterns") or ())
    if "value" not in pats:
        return {"ok": False, "error": "no_uia_value", "element": uia_session.element_summary(el_target)}
    try:
        vp = _get_pattern(UIA, el, "value")
        vp.SetValue(str(text))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"value_set_failed: {type(exc).__name__}: {exc}",
            "element": uia_session.element_summary(el_target),
        }
    verified = None
    try:
        got = vp.CurrentValue
        verified = (got == str(text))
    except Exception:
        verified = None
    return {
        "ok": True,
        "dispatched": True,
        "method": "uia.value",
        "verified": verified,
        "element": uia_session.element_summary(el_target),
    }
