import os
import time

import numpy as np
import pytest

from app_index import AppIndex, installed_app_summary, default_roots
from asr_refine import clean_text, choose_refined_text, SenseVoiceRefiner


def test_app_index_scans_filters_and_caches(tmp_path):
    desk = tmp_path / "Desktop"
    (desk / "Sub").mkdir(parents=True)
    for name in ("微信.lnk", "Steam.url", "卸载工具.lnk", "Uninstall App.lnk", "说明.txt", "QQ.exe"):
        (desk / name).write_text("x", encoding="utf-8")
    (desk / "Sub" / "网易云音乐.lnk").write_text("x", encoding="utf-8")
    idx = AppIndex(roots=[str(desk)], ttl=60)
    apps = idx.get(limit=50)
    names = [a["name"] for a in apps]
    assert "微信" in names and "Steam" in names and "QQ" in names and "网易云音乐" in names
    assert all("卸载" not in n and "Uninstall" not in n for n in names)
    assert "说明" not in names
    summary = idx.summary(limit=50)
    assert "微信" in summary and "、" in summary
    # cache: adding a file within TTL doesn't change results until invalidate
    (desk / "新应用.lnk").write_text("x", encoding="utf-8")
    assert "新应用" not in idx.summary(limit=50)
    idx.invalidate()
    assert "新应用" in idx.summary(limit=50)


def test_choose_refined_text_and_clean():
    assert choose_refined_text("打开记本", "打开记事本。") == ("打开记事本。", True)
    assert choose_refined_text("打开记事本", "") == ("打开记事本", False)
    assert choose_refined_text("打开记事本", "。。。") == ("打开记事本", False)
    assert clean_text("  ") == "" and clean_text("你好") == "你好"


def test_sense_voice_refiner_with_injected_recognizer():
    class FakeStream:
        def __init__(self):
            self.result = type("R", (), {"text": ""})()
        def accept_waveform(self, sr, arr):
            # record peak loudness to prove audio reached recognizer
            self._peak = float(np.max(np.abs(arr)))
        def input_finished(self):
            pass

    class FakeRec:
        def create_stream(self):
            return FakeStream()
        def decode_stream(self, stream):
            stream.result.text = "今天天气怎么样"
        def get_result(self, stream):
            return stream.result

    refiner = SenseVoiceRefiner(recognizer_factory=lambda: FakeRec())
    res = refiner.refine(np.ones(16000, dtype=np.int16), "今天天汽怎么样")
    assert res["used_refine"] is True
    assert res["text"] == "今天天气怎么样"
    assert res["stream_text"] == "今天天汽怎么样"
    assert res["elapsed_ms"] >= 0


def test_sense_voice_refiner_failure_falls_back():
    def factory():
        raise RuntimeError("model missing")
    refiner = SenseVoiceRefiner(recognizer_factory=factory)
    res = refiner.refine(np.zeros(1600, dtype=np.int16), "打开浏览器")
    assert res["used_refine"] is False and res["text"] == "打开浏览器" and res["sense_text"] == ""
