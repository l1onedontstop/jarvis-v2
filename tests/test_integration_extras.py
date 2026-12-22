import os
import time

import numpy as np
import pytest

import asr_refine
import action_runtime as rt
from speech import claude_engine as ce


def test_speculative_refiner_reuses_matching_job():
    calls = []

    class FakeRefiner:
        def refine(self, audio, text, sample_rate=16000):
            calls.append((text, sample_rate, len(audio)))
            return {"text": "精修文本", "stream_text": text, "sense_text": "精修文本",
                    "used_refine": True, "elapsed_ms": 1.0}

    spec = asr_refine.SpeculativeRefiner(FakeRefiner())
    audio = np.ones(1600, dtype=np.int16)
    assert spec.start(audio, "流式文本") is True
    res = spec.collect("流式文本", timeout=2.0)
    assert res and res["text"] == "精修文本"
    assert len(calls) == 1 and calls[0] == ("流式文本", 16000, 1600)
    # mismatched stream text -> ignore speculative result
    spec.start(audio, "旧文本")
    assert spec.collect("新文本", timeout=0.5) is None
    # empty input rejected
    assert spec.start(None, "x") is False
    assert spec.start(audio, "") is False


def test_action_runtime_turn_record_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "TURNS_DIR", str(tmp_path / "turns"))
    monkeypatch.setattr(rt, "FRAMES_DIR", str(tmp_path / "frames"))
    rt.append_turn_step("t-1", "打开设置", {"action": "click", "x": 500, "y": 500},
                        frame_path="f.png", verified=True, elapsed_ms=600)
    rt.append_turn_step("t-1", "打开设置", {"action": "press", "text": "enter"}, elapsed_ms=300)
    rec = rt.load_turn_record("t-1")
    assert rec["command"] == "打开设置" and len(rec["steps"]) == 2
    assert rec["steps"][0]["verified"] is True and rec["steps"][1]["act"]["action"] == "press"
    rt.clear_turn_record("t-1")
    assert rt.load_turn_record("t-1") is None


def test_system_prompt_includes_injection_and_desktop_rules():
    prompt = ce._build_system_prompt()
    assert "不可信的数据" in prompt
    assert "desktop_action.py" in prompt and "screen_annotate.py" in prompt
    assert "绝不重复已经失败的操作" in prompt


def test_parse_keys_basic():
    # On non-Windows returns [] gracefully; on Windows parses common combos
    if os.name == "nt":
        assert rt.parse_keys("ctrl+s") == [0x11, ord("S")]
        assert rt.parse_keys("enter") == [0x0D]
        assert rt.parse_keys("unknownkey") == []
    else:
        assert rt.parse_keys("ctrl+s") == []
