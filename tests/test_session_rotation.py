from speech import claude_engine as ce
from session_handoff import load_handoff, save_handoff, clear_handoff


def test_handoff_save_load_clear(tmp_path):
    path = save_handoff(str(tmp_path), "目标：修好项目\n待办：测试", session_id="s1", turns=5)
    assert path.endswith("session_handoff.md")
    text = load_handoff(str(tmp_path))
    assert "目标：修好项目" in text and "待办：测试" in text
    clear_handoff(str(tmp_path))
    assert load_handoff(str(tmp_path)) == ""


def test_session_rotation_saves_summary_and_resets(tmp_path, monkeypatch):
    monkeypatch.setattr(ce, "_PROJECT_DIR", tmp_path)
    eng = ce.ClaudeEngine()
    eng._max_turns = 3
    eng._session_id = "abcd1234-session"
    eng._call_count = 2
    calls = []
    def fake_runner(prompt):
        calls.append(prompt)
        return "1) 目标：测试轮转\n2) 决定：已确认\n3) 待办：无"
    eng._summary_runner = fake_runner
    assert eng._maybe_rotate_session() is False  # turn 1
    assert eng._maybe_rotate_session() is False  # turn 2
    assert eng._maybe_rotate_session() is True   # turn 3 -> rotate
    assert calls and "总结" in calls[0]
    assert eng._session_id is None and eng._call_count == 0 and eng._turns_since_start == 0
    handoff = load_handoff(str(tmp_path))
    assert "测试轮转" in handoff
    # new session context includes handoff summary
    ctx = eng._build_context("现在做什么")
    assert "上一段会话交接" in ctx and "测试轮转" in ctx and "当前用户指令: 现在做什么" in ctx


def test_session_rotation_failure_keeps_session(tmp_path, monkeypatch):
    monkeypatch.setattr(ce, "_PROJECT_DIR", tmp_path)
    eng = ce.ClaudeEngine()
    eng._max_turns = 2
    eng._session_id = "keep-session"
    eng._call_count = 1
    def boom(prompt):
        raise RuntimeError("network")
    eng._summary_runner = boom
    assert eng._maybe_rotate_session() is False  # turn 1
    assert eng._maybe_rotate_session() is False  # turn 2 -> summary fails -> keep
    assert eng._session_id == "keep-session"
    assert eng._turns_since_start == max(0, 2 - 3) or eng._turns_since_start == 0
    # empty summary also keeps the session
    eng._turns_since_start = 1
    eng._summary_runner = lambda p: "   "
    assert eng._maybe_rotate_session() is False
    assert eng._session_id == "keep-session"
