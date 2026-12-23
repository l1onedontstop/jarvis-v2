"""UIA control-tree pure helpers + desktop backend abstraction (no real COM)."""
import numpy as np
from PIL import Image

import desktop_backend
import uia_tree
from uia_tree import (
    clamp_rect,
    clean_name,
    element_label,
    elements_to_annotate,
    filter_elements,
    format_elements_table,
    is_interactive,
    role_counts,
)
from visual_annotate import annotate


def raw(role, name, rect, **kw):
    item = {
        "role": role,
        "name": name,
        "rect": rect,
        "offscreen": False,
        "enabled": True,
        "password": False,
        "patterns": [],
        "automation_id": "",
        "class_name": "",
        "hwnd": 0,
        "depth": 2,
    }
    item.update(kw)
    return item


def test_clean_name_collapses_and_truncates():
    assert clean_name(None) == ""
    assert clean_name("  确定\x00\n\t按钮  ") == "确定 按钮"
    long = "长" * 80
    out = clean_name(long, 10)
    assert len(out) == 10 and out.endswith("…")


def test_clamp_rect_orders_clips_and_drops_empty():
    assert clamp_rect([100, 100, 20, 50]) == [20, 50, 100, 100]
    assert clamp_rect([-50, -50, 120, 80], bounds=[0, 0, 100, 200]) == [0, 0, 100, 80]
    assert clamp_rect([200, 200, 300, 300], bounds=[0, 0, 100, 100]) is None
    assert clamp_rect(["bad"]) is None


def test_is_interactive_rules():
    assert is_interactive("button") is True
    assert is_interactive("edit") is True
    assert is_interactive("text") is False
    assert is_interactive("window", ["invoke"]) is False
    assert is_interactive("list", ["selection_item"]) is False
    assert is_interactive("pane", ["invoke"]) is True
    assert is_interactive("custom") is False
    assert is_interactive("document", ["value"]) is True
    assert is_interactive("document", ["text"]) is False


def test_filter_drops_non_actionable_and_assigns_reading_order():
    items = [
        raw("button", "关闭", [400, 500, 450, 540], patterns=["invoke"]),
        raw("button", "确定", [100, 200, 200, 240], patterns=["invoke"]),
        raw("text", "一些说明", [0, 0, 100, 50]),
        raw("pane", "空白面板", [0, 0, 300, 300]),
        raw("window", "窗口", [0, 0, 800, 600], patterns=["invoke"]),
        raw("edit", "搜索", [210, 200, 380, 240], patterns=["value"]),
    ]
    out = filter_elements(items, bounds=[0, 0, 800, 600])
    assert [e["name"] for e in out] == ["确定", "搜索", "关闭"]
    assert [e["index"] for e in out] == [1, 2, 3]


def test_filter_drops_offscreen_tiny_outside_and_duplicates():
    items = [
        raw("button", "看不见", [10, 10, 100, 40], offscreen=True),
        raw("button", "太小", [10, 10, 14, 14]),
        raw("button", "屏外", [900, 10, 980, 50]),
        raw("button", "重复", [100, 100, 200, 140]),
        raw("button", "重复", [100, 100, 200, 140]),
    ]
    out = filter_elements(items, bounds=[0, 0, 800, 600])
    assert len(out) == 1 and out[0]["name"] == "重复" and out[0]["index"] == 1


def test_filter_drops_explorer_uiproperty_cells_but_keeps_real_edits():
    items = [
        raw("edit", "名称", [950, 583, 1186, 602], patterns=["value"], class_name="UIProperty",
            automation_id="System.ItemNameDisplay"),
        raw("edit", "地址栏", [955, 459, 1598, 491], patterns=["value", "text"], class_name="TextBox"),
        raw("edit", "搜索", [1606, 459, 1866, 491], patterns=["value"], class_name="TextBox"),
    ]
    out = filter_elements(items, bounds=[0, 0, 2560, 1440])
    assert [e["name"] for e in out] == ["地址栏", "搜索"]


def test_filter_clips_to_bounds_and_keeps_password_flag_without_value():
    out = filter_elements(
        [raw("edit", "密码", [700, 100, 900, 140], password=True, patterns=["value"])],
        bounds=[0, 0, 800, 600],
    )
    assert len(out) == 1
    el = out[0]
    assert el["rect"] == [700, 100, 800, 140]
    assert el["password"] is True
    assert "value" not in el


def test_filter_cap_prefers_enabled_named_actionable():
    items = []
    for i in range(5):
        items.append(raw("pane", "", [10 + i * 20, 10, 25 + i * 20, 25], patterns=["invoke"]))
    items.append(raw("button", "保存", [300, 300, 360, 340], patterns=["invoke"]))
    items.append(raw("button", "禁用", [400, 300, 460, 340], enabled=False, patterns=["invoke"]))
    out = filter_elements(items, bounds=[0, 0, 800, 600], max_elements=2)
    names = [e["name"] or e["role"] for e in out]
    assert len(out) == 2
    assert "保存" in names and "禁用" not in names
    assert [e["index"] for e in out] == [1, 2]


def test_elements_to_annotate_and_annotate_integration():
    out = filter_elements(
        [
            raw("button", "开始", [100, 90, 280, 170], patterns=["invoke"]),
            raw("edit", "搜索框", [480, 290, 720, 390], patterns=["value"]),
        ],
        bounds=[0, 0, 800, 600],
    )
    ann = elements_to_annotate(out)
    assert ann[0] == {"box": [100, 90, 280, 170], "label": 'button "开始"', "index": 1}
    arr = np.zeros((600, 800, 3), dtype=np.uint8)
    img = Image.fromarray(arr, "RGB")
    annotated, text = annotate(img, ann, zoom=False)
    assert annotated.size == img.size
    assert 'label=\'button "开始"\'' in text and 'label=\'edit "搜索框"\'' in text


def test_element_label_and_format_table():
    el = {"index": 3, "role": "button", "name": "关闭", "rect": [1, 2, 30, 40],
          "patterns": ["invoke"], "enabled": True, "password": False}
    assert element_label(el) == 'button "关闭"'
    assert element_label({"role": "edit", "automation_id": "searchBox", "name": ""}) == 'edit "searchBox"'
    line = format_elements_table([el]).splitlines()[0]
    assert line.startswith("#3 button \"关闭\" @1,2,30,40 [invoke]")
    assert role_counts([el, dict(el)]) == {"button": 2}


def test_collect_texts_filters_orders_and_dedupes():
    items = [
        raw("text", "7", [400, 120, 440, 160]),
        raw("text", "计算器", [10, 10, 120, 40]),
        raw("text", "计算器", [10, 10, 120, 40]),          # duplicate
        raw("text", "", [10, 50, 100, 70]),                # empty
        raw("text", "屏幕外", [900, 10, 980, 40]),          # outside bounds
        raw("text", "隐藏", [10, 80, 100, 100], offscreen=True),
        raw("text", "密码123", [10, 80, 100, 100], password=True),
        raw("button", "七", [10, 100, 60, 140], patterns=["invoke"]),
        raw("text", "标准", [10, 60, 120, 80]),
    ]
    assert uia_tree.collect_texts(items, bounds=[0, 0, 800, 600]) == ["计算器", "标准", "7"]
    assert uia_tree.collect_texts(items, bounds=[0, 0, 800, 600], max_texts=2) == ["计算器", "标准"]


def test_resolve_window_fallbacks_and_matching(monkeypatch):
    wins = [
        {"hwnd": 1, "title": "桌面", "class_name": "Progman", "exe": "explorer.exe", "pid": 10,
         "rect": [0, 0, 100, 100], "foreground": False},
        {"hwnd": 2, "title": "记事本 - 无标题", "class_name": "Notepad", "exe": "Notepad.exe", "pid": 20,
         "rect": [0, 0, 100, 100], "foreground": False},
        {"hwnd": 3, "title": "计算器", "class_name": "ApplicationFrameWindow", "exe": "ApplicationFrameHost.exe",
         "pid": 30, "rect": [0, 0, 100, 100], "foreground": False},
    ]
    monkeypatch.setattr(uia_tree, "list_windows", lambda: wins)
    # No visible foreground (hidden helper) -> topmost non-desktop visible window.
    assert uia_tree.resolve_window()["hwnd"] == 2
    assert uia_tree.resolve_window(title="计算")["hwnd"] == 3
    assert uia_tree.resolve_window(app="notepad.exe")["hwnd"] == 2
    assert uia_tree.resolve_window(pid=30)["hwnd"] == 3
    monkeypatch.setattr(uia_tree, "list_windows", lambda: [dict(wins[0], foreground=True)] + wins[1:])
    assert uia_tree.resolve_window()["hwnd"] == 1


def test_backend_selection_and_capabilities(monkeypatch):
    monkeypatch.delenv("JARVIS_DESKTOP_BACKEND", raising=False)
    b = desktop_backend.get_backend()
    assert isinstance(b, desktop_backend.BuiltinBackend)
    assert b.capabilities()["elements"] is False
    assert b.list_elements() == []

    monkeypatch.setenv("JARVIS_DESKTOP_BACKEND", "uia")
    u = desktop_backend.get_backend()
    assert isinstance(u, desktop_backend.UiaBackend)
    assert u.capabilities()["elements"] is True

    monkeypatch.setenv("JARVIS_DESKTOP_BACKEND", "nonsense")
    assert isinstance(desktop_backend.get_backend(), desktop_backend.BuiltinBackend)


def test_uia_backend_delegates_list_elements_and_swallows_errors(monkeypatch):
    monkeypatch.setattr(uia_tree, "probe", lambda **kw: {"elements": [{"index": 1}]})
    assert desktop_backend.UiaBackend().list_elements(app="x") == [{"index": 1}]

    def boom(**kw):
        raise RuntimeError("no com")

    monkeypatch.setattr(uia_tree, "probe", boom)
    assert desktop_backend.UiaBackend().list_elements() == []


def test_builtin_backend_delegates_execute(monkeypatch):
    import action_runtime

    seen = {}

    def fake_exec(act, shape=None):
        seen["act"], seen["shape"] = act, shape
        return {"ok": True}

    monkeypatch.setattr(action_runtime, "execute_act", fake_exec)
    res = desktop_backend.BuiltinBackend().execute({"action": "wait"}, (600, 800))
    assert res == {"ok": True} and seen == {"act": {"action": "wait"}, "shape": (600, 800)}
