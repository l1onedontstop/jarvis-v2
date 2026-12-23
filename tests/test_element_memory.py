"""Element-signature memory: learning constraints, persistence, safe replay."""
import element_memory as em


WINDOW = {"exe": "Notepad.exe", "class_name": "Notepad", "title": "记事本", "rect": [100, 100, 900, 700],
          "hwnd": 42, "pid": 7, "foreground": True}


def _el(role="button", name="加粗(Ctrl+B)", rect=(300, 250, 350, 280), **kw):
    d = {"index": 3, "role": role, "name": name, "rect": list(rect), "enabled": True,
         "password": False, "patterns": ["invoke"], "automation_id": "", "class_name": ""}
    d.update(kw)
    return d


def _mem(tmp_path):
    return em.ElementMemory(str(tmp_path / "element-memory.json"))


def test_build_signature_stores_identity_and_relative_position(tmp_path):
    sig = em.build_signature(WINDOW, _el())
    assert sig["exe"] == "notepad.exe" and sig["window_class"] == "Notepad"
    assert sig["role"] == "button" and sig["name"] == "加粗(Ctrl+B)"
    # center (325, 265) inside window [100..900]x[100..700] -> rel (0.28125, 0.275)
    assert abs(sig["rel"][0] - 0.28125) < 1e-3 and abs(sig["rel"][1] - 0.275) < 1e-3


def test_remember_refuses_high_risk_commands_and_risky_controls(tmp_path):
    mem = _mem(tmp_path)
    assert mem.remember("发送消息", WINDOW, _el(name="确定")) is False
    assert mem.remember("加粗", WINDOW, _el(name="发送")) is False
    assert mem.remember("打开计算器", WINDOW, _el()) is False   # open commands are not cached keys
    assert mem.remember("", WINDOW, _el()) is False
    assert mem.remember("加粗", WINDOW, _el()) is True
    assert mem.lookup("加粗") is not None
    assert mem.lookup("别的话") is None


def test_persistence_lru_and_refresh(tmp_path):
    path = str(tmp_path / "element-memory.json")
    mem = em.ElementMemory(path, max_entries=2)
    assert mem.remember("加粗", WINDOW, _el())
    assert mem.remember("斜体", WINDOW, _el(name="斜体(Ctrl+I)"))
    assert mem.remember("清除", WINDOW, _el(name="清除"))
    assert list(mem.entries.keys()) == ["斜体", "清除"]   # LRU dropped oldest
    mem2 = em.ElementMemory(path)
    assert mem2.lookup("清除") is not None and mem2.lookup("加粗") is None
    # Another process (desktop_action) adds an entry; refresh picks it up.
    mem3 = em.ElementMemory(path)
    assert mem3.remember("保存", WINDOW, _el(name="保存"))
    mem2.refresh()
    assert mem2.lookup("保存") is not None


def test_report_removes_entry_after_two_failures(tmp_path):
    mem = _mem(tmp_path)
    mem.remember("加粗", WINDOW, _el())
    key = em.command_key("加粗")
    mem.report(key, True)
    assert mem.lookup("加粗")["hits"] == 1
    mem.report(key, False)
    assert mem.lookup("加粗") is not None and mem.lookup("加粗")["fails"] == 1
    mem.report(key, False)
    assert mem.lookup("加粗") is None


def test_choose_candidate_requires_identity_and_prefers_nearest(tmp_path):
    sig = em.build_signature(WINDOW, _el(rect=(300, 250, 350, 280)))
    close = _el(rect=(302, 251, 352, 281))
    far = _el(rect=(700, 600, 750, 630))
    other = _el(name="斜体(Ctrl+I)", rect=(300, 250, 350, 280))
    disabled = _el(rect=(300, 250, 350, 280), enabled=False)
    pwd = _el(rect=(300, 250, 350, 280), password=True)
    chosen = em.choose_candidate([far, other, disabled, pwd, close], WINDOW, sig)
    assert chosen is close
    # Automation id mismatch rejects the candidate.
    sig2 = dict(sig, automation_id="btnBold")
    assert em.choose_candidate([close], WINDOW, sig2) is None


def test_candidate_windows_filters_desktop_and_sorts_foreground():
    sig = {"exe": "notepad.exe", "window_class": "Notepad"}
    wins = [
        {"hwnd": 1, "exe": "explorer.exe", "class_name": "Progman", "title": "Program Manager", "foreground": False},
        {"hwnd": 2, "exe": "Notepad.exe", "class_name": "Notepad", "title": "b", "foreground": False},
        {"hwnd": 3, "exe": "Notepad.exe", "class_name": "Notepad", "title": "a", "foreground": True},
        {"hwnd": 4, "exe": "calc.exe", "class_name": "Calc", "title": "c", "foreground": False},
    ]
    assert [w["hwnd"] for w in em.candidate_windows(wins, sig)] == [3, 2]


def test_replay_text_success_and_failure_paths(tmp_path):
    mem = _mem(tmp_path)
    sig_el = _el()
    mem.remember("加粗", WINDOW, sig_el)
    windows = [
        {"hwnd": 1, "exe": "explorer.exe", "class_name": "Progman", "title": "Program Manager",
         "rect": [0, 0, 100, 100], "foreground": False},
        {"hwnd": 42, "exe": "Notepad.exe", "class_name": "Notepad", "title": "记事本",
         "rect": [120, 130, 920, 730], "foreground": True, "pid": 7},
    ]
    probe_calls = []

    def fake_probe(**kw):
        probe_calls.append(kw)
        # window moved by +20,+30 but layout relative to window is the same
        el = _el(rect=(320, 280, 370, 310))
        return {"window": dict(windows[1], rect=kw and [120, 130, 920, 730]), "elements": [el],
                "texts": [], "stats": {}}

    invoked = []

    def fake_invoke(obs, index):
        invoked.append((obs["exe"], index))
        return {"ok": True, "method": "uia.invoke"}

    res = em.replay_text("加粗", memory=mem, windows_fn=lambda: windows,
                         probe_fn=fake_probe, invoke_fn=fake_invoke)
    assert res["ok"] is True and res["method"] == "uia.invoke" and res["reply"] == "好的，先生。"
    assert probe_calls and invoked == [("Notepad.exe", 3)]
    assert mem.lookup("加粗")["hits"] == 1

    # Element missing twice -> entry dropped, brain handles next time.
    def empty_probe(**kw):
        return {"window": dict(windows[1]), "elements": [], "texts": [], "stats": {}}

    r1 = em.replay_text("加粗", memory=mem, windows_fn=lambda: windows, probe_fn=empty_probe,
                        invoke_fn=fake_invoke)
    r2 = em.replay_text("加粗", memory=mem, windows_fn=lambda: windows, probe_fn=empty_probe,
                        invoke_fn=fake_invoke)
    assert r1["reason"] == "element_not_found" and r2["ok"] is False
    assert mem.lookup("加粗") is None

    # No matching window -> fail without invoking.
    mem.remember("加粗", WINDOW, sig_el)
    r3 = em.replay_text("加粗", memory=mem, windows_fn=lambda: [windows[0]], probe_fn=fake_probe,
                        invoke_fn=fake_invoke)
    assert r3["reason"] == "window_not_found" and len(invoked) == 1
    # Unknown command is a pure miss.
    assert em.replay_text("不存在的口令", memory=mem, windows_fn=lambda: windows,
                          probe_fn=fake_probe, invoke_fn=fake_invoke)["reason"] == "miss"
