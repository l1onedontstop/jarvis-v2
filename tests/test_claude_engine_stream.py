"""Claude 引擎流式解析测试。

覆盖 stream-json 的三种文本来源：content_block_delta（真流式）、assistant
整条消息（无 partial 时的回退）、result（最后兜底）；以及去重、tool_use 传递、
系统提示词的精简/全文切换。用假的 Popen 代替真实 claude 进程，不联网。
"""

import io
import json

import pytest

from speech import claude_engine as ce


# ── stream-json 事件构造 ────────────────────────────────────

def _json(ev):
    return json.dumps(ev, ensure_ascii=False)


def _system():
    return _json({"type": "system", "subtype": "init", "session_id": "s-1"})


def _delta(text):
    return _json({
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
    })


def _assistant(*blocks):
    return _json({
        "type": "assistant",
        "message": {"role": "assistant", "content": list(blocks)},
    })


def _result(text):
    return _json({"type": "result", "subtype": "success", "result": text})


# ── 假进程 ──────────────────────────────────────────────────

class _FakeProc:
    def __init__(self, lines):
        self.stdout = io.StringIO("".join(line + "\n" for line in lines))
        self.stderr = io.StringIO("")
        self.terminated = False

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True


@pytest.fixture
def run_stream(monkeypatch):
    """跑一次 send_and_wait_stream，返回 (文本, chunks, starts, ends, tools, cmd)。"""
    captured = {}

    def _run(lines):
        proc = _FakeProc(lines)

        def _fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            return proc

        monkeypatch.setattr(ce.subprocess, "Popen", _fake_popen)
        monkeypatch.setattr(ce, "_build_system_prompt", lambda: "PERSONA")

        engine = ce.ClaudeEngine()
        chunks, starts, ends, tools = [], [], [], []
        text = engine.send_and_wait_stream(
            "讲个冷笑话",
            on_chunk=chunks.append,
            on_start=lambda: starts.append(1),
            on_end=ends.append,
            on_tool_call=lambda name, args: tools.append((name, args)),
        )
        return text, chunks, starts, ends, tools, captured.get("cmd", [])

    return _run


# ── 流式解析 ────────────────────────────────────────────────

class TestStreamParsing:
    def test_text_deltas_stream_and_not_duplicated(self, run_stream):
        """有 partial 时按增量回调，assistant 的整段文本不再重复朗读。"""
        text, chunks, starts, ends, _tools, _cmd = run_stream([
            _system(),
            _delta("你"),
            _delta("好"),
            _assistant({"type": "text", "text": "你好"}),
            _result("你好"),
        ])

        assert chunks == ["你", "好"]
        assert starts == [1]
        assert text == "你好"
        assert ends == ["你好"]

    def test_fallback_to_assistant_without_partials(self, run_stream):
        """没有任何 partial 事件时，仍从 assistant 事件取全文。"""
        text, chunks, _starts, ends, _tools, _cmd = run_stream([
            _system(),
            _assistant({"type": "text", "text": "你好呀"}),
            _result("你好呀"),
        ])

        assert chunks == ["你好呀"]
        assert text == "你好呀"
        assert ends == ["你好呀"]

    def test_fallback_to_result_when_no_text_events(self, run_stream):
        """既无 partial 也无 assistant 文本时，用 result 兜底。"""
        text, chunks, starts, ends, _tools, _cmd = run_stream([
            _system(),
            _result("只有结果"),
        ])

        assert chunks == []
        assert starts == []
        assert text == "只有结果"
        assert ends == ["只有结果"]

    def test_tool_use_still_delivered_with_partials(self, run_stream):
        """去重只针对 text；tool_use 仍需从 assistant 事件透传给上层。"""
        tool_block = {
            "type": "tool_use", "id": "t1", "name": "Bash",
            "input": {"command": "ls"},
        }
        text, chunks, _starts, _ends, tools, _cmd = run_stream([
            _system(),
            _delta("我看看"),
            _assistant(tool_block),
            _delta("好了"),
            _assistant({"type": "text", "text": "好了"}),
            _result("我看看好了"),
        ])

        assert tools == [("Bash", {"command": "ls"})]
        assert chunks == ["我看看", "好了"]
        assert text == "我看看好了"

    def test_non_text_deltas_ignored(self, run_stream):
        """thinking_delta / input_json_delta 不应进入播报文本。"""
        thinking = _json({
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "内心戏"},
            },
        })
        text, chunks, _starts, _ends, _tools, _cmd = run_stream([
            _system(), thinking, _delta("好"), _result("好"),
        ])

        assert chunks == ["好"]
        assert text == "好"

    def test_command_requests_partial_messages(self, run_stream):
        _text, _chunks, _starts, _ends, _tools, cmd = run_stream([
            _system(), _delta("好"), _result("好"),
        ])

        assert "--include-partial-messages" in cmd
        assert "--output-format" in cmd
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"


# ── 系统提示词 ──────────────────────────────────────────────

class TestSystemPrompt:
    def test_default_uses_compact_persona(self, monkeypatch):
        monkeypatch.delenv("CLAUDE_VOICE_FULL_SOUL", raising=False)
        monkeypatch.setattr(ce, "_load_compact_persona", lambda: "精简人设")
        monkeypatch.setattr(ce, "_load_soul", lambda: "完整SOUL" * 500)

        prompt = ce._build_system_prompt()

        assert "精简人设" in prompt
        assert "完整SOUL" not in prompt
        assert "引擎规则" in prompt

    def test_full_soul_env_override(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_VOICE_FULL_SOUL", "1")
        monkeypatch.setattr(ce, "_load_compact_persona", lambda: "精简人设")
        monkeypatch.setattr(ce, "_load_soul", lambda: "完整SOUL" * 500)

        prompt = ce._build_system_prompt()

        assert "完整SOUL" in prompt
        assert "精简人设" not in prompt

    def test_falls_back_to_full_soul_when_persona_empty(self, monkeypatch):
        monkeypatch.delenv("CLAUDE_VOICE_FULL_SOUL", raising=False)
        monkeypatch.setattr(ce, "_load_compact_persona", lambda: "")
        monkeypatch.setattr(ce, "_load_soul", lambda: "完整SOUL")

        prompt = ce._build_system_prompt()

        assert "完整SOUL" in prompt
