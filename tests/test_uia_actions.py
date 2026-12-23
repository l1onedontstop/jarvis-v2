"""Element matching + UIA pattern dispatch with fake COM objects (no screen)."""
import time

from types import SimpleNamespace

import pytest

import uia_actions
import uia_tree


class Rect:
    def __init__(self, x0, y0, x1, y1):
        self.left, self.top, self.right, self.bottom = x0, y0, x1, y1


class FakeIface:
    def __init__(self, calls, pattern_name, value=None):
        self.calls = calls
        self.pattern_name = pattern_name
        self._value = value

    def Invoke(self):
        self.calls.append((self.pattern_name, "Invoke"))

    def Toggle(self):
        self.calls.append((self.pattern_name, "Toggle"))

    def Select(self):
        self.calls.append((self.pattern_name, "Select"))

    def Expand(self):
        self.calls.append((self.pattern_name, "Expand"))

    def SetValue(self, text):
        self.calls.append((self.pattern_name, "SetValue", text))
        self._value = text

    @property
    def CurrentValue(self):
        return self._value


class FakePattern:
    def __init__(self, pattern_name, iface):
        self.pattern_name = pattern_name
        self.iface = iface

    def __bool__(self):
        return True

    def QueryInterface(self, _iface):
        return self.iface


class FakeEl:
    def __init__(self, role_id, name, rect, *, patterns=(), auto_id="", cls="", enabled=True,
                 offscreen=False, password=False, hwnd=0, calls=None):
        self.CurrentControlType = role_id
        self.CurrentName = name
        self.CurrentBoundingRectangle = Rect(*rect)
        self._patterns = set(patterns)
        self.CurrentAutomationId = auto_id
        self.CurrentClassName = cls
        self.CurrentIsEnabled = enabled
        self.CurrentIsOffscreen = offscreen
        self.CurrentIsPassword = password
        self.CurrentNativeWindowHandle = hwnd
        self._calls = calls if calls is not None else []
        self._ifaces = {p: FakeIface(self._calls, p) for p in self._patterns}
        self._next = None

    def GetCurrentPattern(self, pid):
        name = next((k for k, v in uia_tree.PATTERN_IDS.items() if v == pid), None)
        if name in self._patterns:
            return FakePattern(name, self._ifaces[name])
        return None


class FakeWalker:
    def __init__(self, children):
        self.children = children

    def GetFirstChildElement(self, el):
        kids = self.children.get(id(el), [])
        for a, b in zip(kids, kids[1:]):
            a._next = b
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el):
        return getattr(el, "_next", None)


class FakeUIA:
    IUIAutomationInvokePattern = "invoke"
    IUIAutomationTogglePattern = "toggle"
    IUIAutomationSelectionItemPattern = "selection_item"
    IUIAutomationExpandCollapsePattern = "expand_collapse"
    IUIAutomationValuePattern = "value"


BUTTON = 50000
CHECKBOX = 50002
EDIT = 50004
TABITEM = 50019
WINDOW = 50032


def _tree():
    calls = []
    root = FakeEl(WINDOW, "窗口", [0, 0, 800, 600])
    b_send = FakeEl(BUTTON, "发送", [100, 100, 160, 130], patterns=["invoke"], auto_id="sendBtn", calls=calls)
    b_close1 = FakeEl(BUTTON, "关闭", [200, 10, 240, 40], patterns=["invoke"], calls=calls)
    b_close2 = FakeEl(BUTTON, "关闭", [600, 300, 640, 330], patterns=["invoke"], calls=calls)
    edit = FakeEl(EDIT, "搜索", [50, 50, 250, 80], patterns=["value", "text"], calls=calls)
    chk = FakeEl(CHECKBOX, "同意", [50, 200, 70, 220], patterns=["toggle"], calls=calls)
    tab = FakeEl(TABITEM, "页1", [10, 10, 80, 40], patterns=["selection_item"], calls=calls)
    walker = FakeWalker({id(root): [b_send, edit, chk, b_close1, tab, b_close2]})
    return root, walker, calls, {"send": b_send, "close1": b_close1, "close2": b_close2, "edit": edit, "chk": chk, "tab": tab}


def _target(role_id, name, rect, **kw):
    d = {"role": uia_tree.ROLE_BY_ID[role_id], "name": name, "rect": list(rect),
         "automation_id": kw.get("auto_id", ""), "class_name": ""}
    return d


def _prepare(monkeypatch, root, walker, calls, obs=None):
    obs = obs or {"observed_at": time.time(), "hwnd": 1, "pid": 2, "elements": []}
    monkeypatch.setattr(uia_actions, "_open_target", lambda _obs: (FakeUIA, None, root, walker))
    monkeypatch.setattr(uia_tree, "_uia", lambda: (FakeUIA, None))
    return obs


def test_find_element_matches_role_name_and_rect_not_moved():
    root, walker, calls, els = _tree()
    found, rec = uia_actions.find_element(root, walker, _target(BUTTON, "发送", [100, 100, 160, 130]))
    assert found is els["send"] and rec["role"] == "button" and "invoke" in rec["patterns"]


def test_find_element_rejects_moved_control_and_wrong_role():
    root, walker, calls, els = _tree()
    moved = _target(BUTTON, "发送", [400, 400, 460, 430])
    assert uia_actions.find_element(root, walker, moved)[0] is None
    wrong_role = _target(EDIT, "发送", [100, 100, 160, 130])
    assert uia_actions.find_element(root, walker, wrong_role)[0] is None


def test_find_element_prefers_nearest_duplicate_name():
    root, walker, calls, els = _tree()
    found, _ = uia_actions.find_element(root, walker, _target(BUTTON, "关闭", [602, 302, 642, 332]))
    assert found is els["close2"]


def test_invoke_ref_uses_invoke_pattern(monkeypatch):
    root, walker, calls, els = _tree()
    obs = _prepare(monkeypatch, root, walker, calls)
    ref_el = {"index": 1, "role": "button", "name": "发送", "rect": [100, 100, 160, 130],
              "enabled": True, "patterns": ["invoke"]}
    obs["elements"] = [ref_el]
    r = uia_actions.invoke_ref(obs, 1)
    assert r["ok"] is True and r["method"] == "uia.invoke" and r["dispatched"] is True
    assert ("invoke", "Invoke") in calls


def test_invoke_ref_toggle_select_expand(monkeypatch):
    root, walker, calls, els = _tree()
    obs = _prepare(monkeypatch, root, walker, calls)
    obs["elements"] = [
        {"index": 1, "role": "check_box", "name": "同意", "rect": [50, 200, 70, 220], "enabled": True, "patterns": ["toggle"]},
        {"index": 2, "role": "tab_item", "name": "页1", "rect": [10, 10, 80, 40], "enabled": True, "patterns": ["selection_item"]},
    ]
    assert uia_actions.invoke_ref(obs, 1)["method"] == "uia.toggle"
    assert uia_actions.invoke_ref(obs, 2)["method"] == "uia.selection_item"
    assert ("toggle", "Toggle") in calls and ("selection_item", "Select") in calls


def test_invoke_ref_reports_no_pattern_and_missing(monkeypatch):
    root, walker, calls, els = _tree()
    obs = _prepare(monkeypatch, root, walker, calls)
    obs["elements"] = [{"index": 1, "role": "edit", "name": "搜索", "rect": [50, 50, 250, 80],
                        "enabled": True, "patterns": ["value"]}]
    r = uia_actions.invoke_ref(obs, 1)
    assert r["ok"] is False and r["error"] == "no_uia_pattern"
    obs["elements"] = [{"index": 1, "role": "button", "name": "不存在", "rect": [100, 100, 160, 130],
                        "enabled": True, "patterns": ["invoke"]}]
    assert uia_actions.invoke_ref(obs, 1)["error"] == "element_not_found"


def test_set_value_ref_writes_and_reads_back(monkeypatch):
    root, walker, calls, els = _tree()
    obs = _prepare(monkeypatch, root, walker, calls)
    obs["elements"] = [{"index": 1, "role": "edit", "name": "搜索", "rect": [50, 50, 250, 80],
                        "enabled": True, "patterns": ["value"], "password": False}]
    r = uia_actions.set_value_ref(obs, 1, "你好")
    assert r["ok"] is True and r["method"] == "uia.value" and r["verified"] is True
    assert ("value", "SetValue", "你好") in calls


def test_set_value_ref_refuses_password_and_missing_pattern(monkeypatch):
    root, walker, calls, els = _tree()
    obs = _prepare(monkeypatch, root, walker, calls)
    obs["elements"] = [{"index": 1, "role": "edit", "name": "搜索", "rect": [50, 50, 250, 80],
                        "enabled": True, "patterns": ["value"], "password": True}]
    assert uia_actions.set_value_ref(obs, 1, "x")["error"] == "password_field"
    obs["elements"] = [{"index": 1, "role": "button", "name": "发送", "rect": [100, 100, 160, 130],
                        "enabled": True, "patterns": ["invoke"], "password": False}]
    assert uia_actions.set_value_ref(obs, 1, "x")["error"] == "no_uia_value"


def test_actions_report_stale_observation_without_touching_com(monkeypatch):
    obs = {"observed_at": 0.0, "hwnd": 1, "pid": 2,
           "elements": [{"index": 1, "role": "button", "name": "发送", "rect": [0, 0, 10, 10],
                         "enabled": True, "patterns": ["invoke"]}]}
    r = uia_actions.invoke_ref(obs, 1)
    assert r["ok"] is False and r["error"] == "stale_observation"
