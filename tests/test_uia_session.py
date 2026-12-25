"""Observation store, freshness, risk floor and hit-test helpers (no COM)."""
import json

import uia_session


def _obs(now=1000.0, elements=None):
    return {
        "version": 1,
        "observed_at": now,
        "hwnd": 123,
        "pid": 456,
        "exe": "notepad.exe",
        "title": "记事本",
        "rect": [0, 0, 800, 600],
        "elements": elements if elements is not None else [
            {"index": 1, "role": "edit", "name": "搜索", "rect": [10, 10, 110, 40],
             "enabled": True, "password": False, "patterns": ["value"]},
            {"index": 2, "role": "button", "name": "发送", "rect": [200, 10, 260, 40],
             "enabled": True, "password": False, "patterns": ["invoke"]},
            {"index": 3, "role": "button", "name": "禁用", "rect": [300, 10, 360, 40],
             "enabled": False, "password": False, "patterns": ["invoke"]},
        ],
    }


def test_normalize_ref_accepts_numbers_and_hash_strings():
    assert uia_session.normalize_ref(3) == 3
    assert uia_session.normalize_ref("#3") == 3
    assert uia_session.normalize_ref(" 12 ") == 12
    for bad in (0, -1, True, "abc", "", None, "#", 2.5):
        assert uia_session.normalize_ref(bad) is None


def test_parse_ref_list():
    assert uia_session.parse_ref_list("5, 26 #32") == [5, 26, 32]
    assert uia_session.parse_ref_list("#5 26，32") == [5, 26, 32]
    for bad in ("", "  , ", "5,abc", "0", "1,2,3", "x"):
        try:
            uia_session.parse_ref_list(bad, max_refs=2)
            raise AssertionError(f"should fail: {bad!r}")
        except ValueError:
            pass


def test_build_save_load_roundtrip(tmp_path):
    probe = {
        "window": {"hwnd": 9, "pid": 8, "exe": "x.exe", "title": "T", "class_name": "C", "rect": [0, 0, 10, 10]},
        "elements": [{"index": 1, "role": "button", "name": "确定", "rect": [0, 0, 10, 10]}],
    }
    obs = uia_session.build_observation(probe, now=123.5)
    assert obs["hwnd"] == 9 and obs["observed_at"] == 123.5 and len(obs["elements"]) == 1
    path = str(tmp_path / "obs.json")
    uia_session.save_observation(obs, path=path)
    assert json.load(open(path, encoding="utf-8"))["pid"] == 8
    loaded = uia_session.load_observation(path=path)
    assert loaded == obs
    assert uia_session.load_observation(path=str(tmp_path / "missing.json")) is None


def test_freshness_uses_max_age():
    obs = _obs(now=1000.0)
    assert uia_session.is_fresh(obs, now=1015.0) is True   # default 15 s
    assert uia_session.is_fresh(obs, now=1015.1) is False
    assert uia_session.is_fresh(obs, max_age_s=5.0, now=1004.0) is True
    assert uia_session.is_fresh(obs, max_age_s=5.0, now=1005.5) is False
    assert uia_session.is_fresh(None) is False
    assert abs(uia_session.observation_age(obs, now=1010.0) - 10.0) < 1e-6


def test_resolve_ref_error_codes():
    obs = _obs(now=1000.0)
    el, err = uia_session.resolve_ref(None, 1, now=1001.0)
    assert el is None and err == "no_observation"
    el, err = uia_session.resolve_ref(obs, 1, now=1100.0)
    assert el is None and err == "stale_observation"
    el, err = uia_session.resolve_ref(obs, 99, now=1001.0)
    assert el is None and err == "unknown_element"
    el, err = uia_session.resolve_ref(obs, 3, now=1001.0)
    assert el is None and err == "disabled_element"
    el, err = uia_session.resolve_ref(obs, "#2", now=1001.0)
    assert err is None and el["name"] == "发送"
    assert uia_session.element_center(el) == (230, 25)


def test_element_summary_is_compact_and_has_no_values():
    el = {"index": 2, "role": "edit", "name": "密码", "rect": [1, 2, 3, 4], "enabled": True,
          "password": True, "patterns": ["value"], "value": "secret", "secret": "x"}
    s = uia_session.element_summary(el)
    assert s == {"index": 2, "role": "edit", "name": "密码", "rect": [1, 2, 3, 4],
                 "enabled": True, "password": True, "patterns": ["value"]}


def test_risky_element_reason_detects_send_delete_pay():
    for name in [
        "发送", "发送消息", "删除所有记录", "立即支付", "Delete selected", "Send message",
        "Buy now", "Checkout", "Payment history 关闭",
    ]:
        reason = uia_session.risky_element_reason({"name": name})
        assert reason and reason.lower() in name.lower()
    for benign in ("确定", "取消", "搜索", "Newsletter", "Sending later", ""):
        assert uia_session.risky_element_reason({"name": benign}) == ""


def test_confirmation_requires_env_flag_only_for_risky_names():
    risky = {"name": "发送"}
    benign = {"name": "确定"}
    assert uia_session.confirmation_error(risky, environ={}) is not None
    assert uia_session.confirmation_error(risky, environ={"JARVIS_RISK_CONFIRMED": "1"}) is None
    assert uia_session.confirmation_error(risky, environ={"JARVIS_RISK_CONFIRMED": "0"}) is not None
    assert uia_session.confirmation_error(benign, environ={}) is None
    assert uia_session.risk_confirmed_in_turn({"JARVIS_RISK_CONFIRMED": "true"}) is True


def test_liveness_helpers_fail_closed_for_invalid_targets():
    assert uia_session.window_alive(0) is False
    assert uia_session.point_hits_target(0, 5, 5) is False
    assert uia_session.pid_at_point(0, 0) >= 0
