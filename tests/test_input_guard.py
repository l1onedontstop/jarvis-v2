"""Takeover detector + per-turn stop flag (pure logic, no hooks needed)."""
import json

import input_guard
from input_guard import TakeoverDetector


def test_detector_ignores_injected_input():
    d = TakeoverDetector()
    assert d.feed_key(0x41, injected=True) is None
    assert d.feed_mouse(0x0201, injected=True) is None


def test_detector_reports_keyboard_and_mouse():
    d = TakeoverDetector()
    assert d.feed_key(0x41, now=1.0) == "keyboard"
    assert d.feed_mouse(0x0201, now=1.5) == "mouse"
    assert d.feed_mouse(0x0200, now=1.6) is None  # mouse move is not takeover
    assert d.feed_mouse(0x020A, now=1.7) == "mouse"  # wheel is


def test_double_escape_within_window_and_reset_after_other_key():
    d = TakeoverDetector(double_esc_window_s=0.6)
    assert d.feed_key(0x1B, now=10.0) == "keyboard"
    assert d.feed_key(0x1B, now=10.5) == "double_escape"
    # After firing, the next Esc starts a fresh pair.
    assert d.feed_key(0x1B, now=10.6) == "keyboard"
    assert d.feed_key(0x1B, now=11.5) == "keyboard"  # too slow: just another single Esc
    assert d.feed_key(0x41, now=11.6) == "keyboard"  # other key resets pair
    assert d.feed_key(0x1B, now=11.7) == "keyboard"
    d.reset()
    assert d.feed_key(0x1B, now=12.0) == "keyboard"


def test_stop_flag_roundtrip_and_turn_scoping(tmp_path):
    path = str(tmp_path / "turn_stop.flag")
    input_guard.signal_turn_stop("7", "double_escape", path=path)
    assert input_guard.stop_reason_for_turn("7", path=path) == "double_escape"
    assert input_guard.stop_reason_for_turn("8", path=path) is None
    assert input_guard.stop_reason_for_turn("", path=path) is None
    # Expires for CLI checks after the max age.
    import time as _t

    old = _t.time() - input_guard.STOP_FLAG_MAX_AGE_S - 5
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"turn_id": "7", "reason": "mouse", "ts": old}, f)
    assert input_guard.stop_reason_for_turn("7", path=path) is None
    # clear only removes the matching turn.
    input_guard.signal_turn_stop("9", "keyboard", path=path)
    input_guard.clear_turn_stop("7", path=path)
    assert input_guard.stop_reason_for_turn("9", path=path) == "keyboard"
    input_guard.clear_turn_stop("9", path=path)
    assert input_guard.stop_reason_for_turn("9", path=path) is None


def test_guard_cycle_arm_fire_once_disarm():
    seen = []
    g = input_guard.InputGuard()
    g.arm("3", lambda reason, tid: seen.append((reason, tid)))
    g._fire("mouse")
    g._fire("keyboard")  # only first fire per arm
    g.disarm()
    g._fire("mouse")
    assert seen == [("mouse", "3")]
    g.arm("4", lambda reason, tid: seen.append((reason, tid)))
    assert g.armed_turn() == "4"
    g._fire(None)
    g._fire("double_escape")
    assert seen[-1] == ("double_escape", "4")
