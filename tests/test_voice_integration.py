"""Integration tests for action memory learning/replay wired into
VoiceAssistant methods (using a lightweight dummy instance, no audio/models)."""

import numpy as np
import pytest
from PIL import Image

import os
import speech.voice_assistant as va
os.environ.pop("VOICE_ASSISTANT_TTS_MAX_SENTENCES", None)  # avoid polluting other tests with .env value
import action_runtime as rt


def make_img(seed=0):
    rng = np.random.default_rng(seed)
    return rng.integers(40, 190, size=(720, 1280, 3), dtype=np.uint8)


@pytest.fixture
def dummy(tmp_path, monkeypatch):
    monkeypatch.setattr(va, "_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(rt, "TURNS_DIR", str(tmp_path / "turns"))
    monkeypatch.setattr(rt, "FRAMES_DIR", str(tmp_path / "frames"))
    v = object.__new__(va.VoiceAssistant)
    v._action_memory_enabled = True
    v._action_frames = None
    v._action_cache = None
    v._sequence_cache = None
    return v


def _save(path, arr):
    Image.fromarray(arr).save(path)


def test_learn_single_click_and_replay(dummy, tmp_path, monkeypatch):
    img = make_img(1)
    fp = str(tmp_path / "before.png")
    _save(fp, img)
    rt.append_turn_step("7", "开始游戏", {"action": "click", "x": 500, "y": 500},
                        frame_path=fp, verified=True, elapsed_ms=500)
    dummy._learn_from_turn(7, "开始游戏")
    cache, seq = dummy._get_action_caches()
    assert cache.stats()["commands"] == 1
    assert rt.load_turn_record("7") is None  # record consumed

    calls = []
    monkeypatch.setattr(rt, "execute_act", lambda act, shape=None: (calls.append(dict(act)) or {"ok": True}))
    monkeypatch.setattr(rt, "capture_screen_rgb", lambda: img)
    reply = dummy._try_local_replay("开始游戏")
    assert reply == "好的，先生。"
    assert calls == [{"action": "click", "x": 500.0, "y": 500.0}]

    # screen changed -> cache miss -> fall back to main brain (None) and no action
    calls.clear()
    changed = img.copy()
    changed[300:480, 560:720] = 250
    monkeypatch.setattr(rt, "capture_screen_rgb", lambda: changed)
    assert dummy._try_local_replay("开始游戏") is None
    assert calls == []


def test_high_risk_command_never_replayed_or_learned(dummy, tmp_path, monkeypatch):
    img = make_img(2)
    fp = str(tmp_path / "f.png")
    _save(fp, img)
    rt.append_turn_step("9", "删除所有文件", {"action": "click", "x": 500, "y": 500},
                        frame_path=fp, verified=True, elapsed_ms=500)
    dummy._learn_from_turn(9, "删除所有文件")
    cache, _ = dummy._get_action_caches()
    assert cache.stats()["commands"] == 0
    calls = []
    monkeypatch.setattr(rt, "execute_act", lambda act, shape=None: (calls.append(act) or {"ok": True}))
    monkeypatch.setattr(rt, "capture_screen_rgb", lambda: img)
    assert dummy._try_local_replay("删除所有文件") is None
    assert calls == []


def test_learn_and_replay_two_step_sequence(dummy, tmp_path, monkeypatch):
    img1, img2 = make_img(11), make_img(12)
    fp1 = str(tmp_path / "s1.png"); fp2 = str(tmp_path / "s2.png")
    _save(fp1, img1); _save(fp2, img2)
    rt.append_turn_step("12", "进入房间准备", {"action": "click", "x": 400, "y": 400},
                        frame_path=fp1, verified=True, elapsed_ms=400)
    rt.append_turn_step("12", "进入房间准备", {"action": "click", "x": 700, "y": 450},
                        frame_path=fp2, verified=True, elapsed_ms=500)
    dummy._learn_from_turn(12, "进入房间准备")
    cache, seq = dummy._get_action_caches()
    assert seq.stats()["sequences"] == 1
    # after step 0 executes, screen becomes img2; step 1 anchor verifies against img2
    state = {"n": 0}
    calls = []
    def fake_capture():
        state["n"] += 1
        return img1 if state["n"] == 1 else img2
    monkeypatch.setattr(rt, "capture_screen_rgb", fake_capture)
    monkeypatch.setattr(rt, "execute_act", lambda act, shape=None: (calls.append(dict(act)) or {"ok": True}))
    reply = dummy._try_local_replay("进入房间准备")
    assert reply == "好的，先生。"
    assert [(c["x"], c["y"]) for c in calls] == [(400.0, 400.0), (700.0, 450.0)]
    dummy._action_frames.add("check-first", img1)
    assert seq.match("进入房间准备", "check-first") is not None


def test_risk_guard_blocks_high_risk_voice_command(dummy):
    # Simulate _on_recognized prologue logic via RiskGuard directly
    from safety_guard import RiskGuard
    g = RiskGuard(mode="matters")
    assert g.check("打开记事本") is None
    assert g.check("删除桌面所有文件") == ["delete"]
    assert g.has_pending and "删除" in g.pending_text
    assert g.resolve_reply("取消") == "cancel" and not g.has_pending
