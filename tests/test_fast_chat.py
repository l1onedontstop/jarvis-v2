"""Tier 1 fast chat model: streaming, [AGENT] handoff, fail-open behaviour."""
from types import SimpleNamespace

import pytest

from fast_chat import AgentHandoff, FastChat, HandoffFilter


class FakeCompletions:
    def __init__(self, pieces=None, exc=None):
        self.pieces = pieces or []
        self.exc = exc
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=p))])
                     for p in self.pieces])


class FakeClient:
    def __init__(self, completions):
        self.chat = SimpleNamespace(completions=completions)


def _fc(pieces=None, exc=None):
    comp = FakeCompletions(pieces, exc=exc)
    fc = FastChat(client_factory=lambda: FakeClient(comp), model="test-model", max_tokens=50, enabled=True)
    return fc, comp


def test_unavailable_without_key_or_factory(monkeypatch):
    monkeypatch.delenv("JARVIS_FAST_CHAT_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_FAST_CHAT_ENABLED", raising=False)
    fc = FastChat()
    assert fc.available is False and fc.is_available() is False
    with pytest.raises(AgentHandoff):
        fc.stream_reply("讲个笑话")


def test_dormant_by_default_even_with_key(monkeypatch):
    monkeypatch.setenv("JARVIS_FAST_CHAT_API_KEY", "sk-test")
    monkeypatch.delenv("JARVIS_FAST_CHAT_ENABLED", raising=False)
    fc = FastChat()
    assert fc.available is False and fc.is_available() is False
    with pytest.raises(AgentHandoff):
        fc.stream_reply("讲个笑话")
    monkeypatch.setenv("JARVIS_FAST_CHAT_ENABLED", "0")
    assert FastChat().available is False


def test_env_configuration(monkeypatch):
    monkeypatch.setenv("JARVIS_FAST_CHAT_ENABLED", "1")
    monkeypatch.setenv("JARVIS_FAST_CHAT_API_KEY", "sk-test")
    monkeypatch.setenv("JARVIS_FAST_CHAT_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("JARVIS_FAST_CHAT_MODEL", "my-model")
    monkeypatch.setenv("JARVIS_FAST_CHAT_MAX_TOKENS", "77")
    fc = FastChat()
    assert fc.available and fc.base_url == "https://example.test/v1"
    assert fc.model == "my-model" and fc.max_tokens == 77


def test_stream_reply_pieces_and_callbacks():
    fc, comp = _fc(["先生，", "今天也要", "加油。\n"])
    started, chunks, ended = [], [], []
    reply = fc.stream_reply(
        "夸夸我", context="user: 你好\nai: 在的，先生。",
        on_start=lambda: started.append(1),
        on_chunk=chunks.append,
        on_end=ended.append,
    )
    assert reply == "先生，今天也要加油。"
    assert started == [1] and chunks == ["先生，", "今天也要", "加油。\n"]
    assert ended == ["先生，今天也要加油。"]
    call = comp.calls[0]
    assert call["model"] == "test-model" and call["stream"] is True and call["max_tokens"] == 50
    system_msg = call["messages"][0]
    assert system_msg["role"] == "system" and "[AGENT]" in system_msg["content"]
    assert "近期对话" in system_msg["content"]
    assert call["messages"][1] == {"role": "user", "content": "夸夸我"}


def test_agent_marker_split_across_chunks_hands_off_silently():
    fc, _ = _fc([" ", "[", "AG", "ENT]"])
    started, chunks = [], []
    with pytest.raises(AgentHandoff) as ei:
        fc.stream_reply("帮我查明天股价", on_start=lambda: started.append(1), on_chunk=chunks.append)
    assert "model_requested_agent" in str(ei.value)
    assert started == [] and chunks == []


def test_normal_bracketed_text_is_not_mistaken_for_marker():
    f = HandoffFilter()
    assert f.feed("[") == ""
    assert f.feed("温馨") == "[温馨"
    assert f.feed("提示") == "提示"
    assert f.flush() == ""
    fc, _ = _fc(["[小贴士] ", "多喝水。"])
    out = []
    assert fc.stream_reply("给点建议", on_chunk=out.append) == "[小贴士] 多喝水。"
    assert out == ["[小贴士] ", "多喝水。"]


def test_request_failure_and_empty_reply_hand_off():
    fc, _ = _fc(exc=RuntimeError("boom"))
    with pytest.raises(AgentHandoff) as ei:
        fc.stream_reply("你好")
    assert "fast_chat_request_failed" in str(ei.value)
    fc2, _ = _fc(["", "  "])
    with pytest.raises(AgentHandoff):
        fc2.stream_reply("你好")
