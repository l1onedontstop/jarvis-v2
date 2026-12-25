"""Unit tests for Lingyu-inspired action/sequence memory and text normalization."""

import base64
import json

import numpy as np
import pytest

from text_normalize import normalize_command, canonical_command
from safety_guard import verify_visible_change, is_high_risk_text
from action_memory import (
    ActionCache, SequenceCache, FrameStore, sample_patch, compare_patch, GRID,
    normalize_sequence_key,
)


def make_image(width=1280, height=720, seed=0, patch_color=None):
    rng = np.random.default_rng(seed)
    img = rng.integers(50, 180, size=(height, width, 3), dtype=np.uint8)
    # add a distinctive bright button somewhere
    if patch_color is not None:
        img[300:420, 500:700] = patch_color
    return img


def test_normalize_strips_fillers_and_maps_synonyms():
    assert normalize_command("帮我点一下 确认 按钮") == "确定"
    assert normalize_command("请打开设置") == ""  # open-app route is not cached
    assert normalize_command("这个") == ""
    assert normalize_command("继续") == ""
    assert normalize_command("10") == ""
    assert normalize_command("点击 刷新一下") == "刷新"
    assert canonical_command("好的，帮我打开浏览器吧") == "打开浏览器"


def test_sample_patch_rejects_flat_and_out_of_range():
    flat = np.full((720, 1280, 3), 128, dtype=np.uint8)
    assert sample_patch(flat, 500, 500) is None
    textured = make_image()
    assert sample_patch(textured, 500, 500) is not None
    assert sample_patch(textured, -1, 500) is None


def test_action_cache_remember_match_and_invalidate(tmp_path):
    cache = ActionCache(str(tmp_path / "action-cache.json"))
    frame = make_image(seed=1)
    cache.set_frame("f1", frame)
    # Need a non-flat patch around normalized (500, 500) -> pixel (640, 360)
    assert cache.remember("开始游戏", {"action": "click", "x": 500, "y": 500}, "f1")
    hit = cache.match("请帮我点一下开始游戏吧", "f1")
    assert hit and hit["x"] == 500 and hit["y"] == 500 and hit["action"] == "click"

    # UI changed at target -> fingerprint mismatch -> no hit (falls back to model)
    changed = frame.copy()
    changed[300:450, 580:720] = 5
    cache.set_frame("f2", changed)
    assert cache.match("开始游戏", "f2") is None

    # ambiguous/dynamic phrases never cached
    assert not cache.remember("这个", {"action": "click", "x": 100, "y": 100}, "f1")
    assert not cache.remember("顺子", {"action": "click", "x": 100, "y": 100}, "f1")

    # only allowed action types
    assert not cache.remember("输入文字", {"action": "type", "x": 100, "y": 100}, "f1")


def test_action_cache_variants_lru_and_persistence(tmp_path):
    path = str(tmp_path / "action-cache.json")
    cache = ActionCache(path, max_commands=3, max_variants=2)
    for i in range(4):
        img = make_image(seed=i + 10)
        cache.set_frame(f"f{i}", img)
        assert cache.remember(f"命令{i}号", {"action": "click", "x": 300 + i * 50, "y": 300}, f"f{i}")
    # LRU: oldest (命令0) evicted when exceeding 3 commands
    assert cache.stats()["commands"] == 3
    assert cache.match("命令0号", "f0") is None
    # variants cap at 2
    img = make_image(seed=99)
    cache.set_frame("fx", img)
    for x in (200, 400, 600):
        cache.remember("多点位动作", {"action": "click", "x": x, "y": 500}, "fx")
    cache.flush()
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    assert len(raw["多点位动作"]) == 2
    reloaded = ActionCache(path)
    assert reloaded.stats()["commands"] >= 2


def test_action_cache_requires_verified_change_when_images_given(tmp_path):
    cache = ActionCache(str(tmp_path / "c.json"))
    before = make_image(seed=5)
    after_same = before.copy()
    after_changed = before.copy()
    after_changed[300:420, 500:700] = 250
    cache.set_frame("f", before)
    assert cache.remember("验证动作", {"action": "click", "x": 500, "y": 500}, "f",
                          before_image=before, after_image=after_same) is False
    assert cache.remember("验证动作", {"action": "click", "x": 500, "y": 500}, "f",
                          before_image=before, after_image=after_changed) is True


def test_sequence_cache_learn_gate_report_and_rejections(tmp_path):
    store = FrameStore()
    cache = ActionCache(str(tmp_path / "a.json"), frames=store)
    seq = SequenceCache(str(tmp_path / "s.json"), cache)
    f1, f2 = make_image(seed=21), make_image(seed=22)
    store.add("f1", f1)
    store.add("f2", f2)
    steps = [
        {"act": {"action": "click", "x": 500, "y": 500}, "frame_id": "f1", "elapsed_ms": 500},
        {"act": {"action": "scroll", "dy": 300}, "frame_id": "f2", "elapsed_ms": 300},
        {"act": {"action": "click", "x": 800, "y": 300}, "frame_id": "f2", "elapsed_ms": 400},
    ]
    # '待机' is safe, two clicks with anchors
    assert seq.remember("打开设置页", steps)
    hit = seq.match("打开设置页", "f1")
    assert hit and len(hit["steps"]) == 3
    # max wait = elapsed*1.8, clamped
    assert hit["steps"][0]["max_wait_ms"] == 900
    # first-step anchor mismatch -> zero-cost miss
    other = make_image(seed=23)
    other[250:450, 450:750] = 0
    store.add("f3", other)
    assert seq.match("打开设置页", "f3") is None
    # two consecutive failures prune
    seq.report(hit["key"], False)
    assert seq.match("打开设置页", "f1") is not None
    seq.report(hit["key"], False)
    assert seq.match("打开设置页", "f1") is None

    # high-risk commands never cached
    assert not seq.remember("删除所有文件", steps)
    # repeated-coordinate detour rejected
    detour = [
        {"act": {"action": "click", "x": 500, "y": 500}, "frame_id": "f1", "elapsed_ms": 300},
        {"act": {"action": "click", "x": 505, "y": 502}, "frame_id": "f2", "elapsed_ms": 300},
    ]
    assert not seq.remember("来回点一下", detour)
    # pure key/open chain without click anchor rejected
    keys = [
        {"act": {"action": "press", "text": "enter"}, "frame_id": "f1", "elapsed_ms": 200},
        {"act": {"action": "press", "text": "tab"}, "frame_id": "f1", "elapsed_ms": 200},
    ]
    assert not seq.remember("按两个键", keys)
    # single step rejected
    assert not seq.remember("只有一步", steps[:1])


def test_sequence_cache_persistence(tmp_path):
    store = FrameStore()
    store.add("f1", make_image(seed=31))
    store.add("f2", make_image(seed=32))
    path = str(tmp_path / "s.json")
    seq = SequenceCache(path, frames=store)
    steps = [
        {"act": {"action": "click", "x": 400, "y": 400}, "frame_id": "f1", "elapsed_ms": 300},
        {"act": {"action": "click", "x": 700, "y": 400}, "frame_id": "f2", "elapsed_ms": 300},
    ]
    assert seq.remember("进入房间准备", steps)
    seq.flush()
    seq2 = SequenceCache(path)
    store2 = FrameStore()
    store2.add("f1", make_image(seed=31))
    seq2.frames = store2
    assert seq2.match("进入房间准备", "f1") is not None


def test_verify_visible_change():
    a = make_image(seed=41)
    b = a.copy()
    res = verify_visible_change(a, b)
    assert res["changed"] is False and res["mae"] == 0.0
    c = a.copy()
    c[300:420, 500:700] = 250
    res2 = verify_visible_change(a, c)
    assert res2["changed"] is True and res2["mae"] > 0
    res3 = verify_visible_change(a, c, bbox=(0, 0, 100, 100))
    assert res3["changed"] is False
