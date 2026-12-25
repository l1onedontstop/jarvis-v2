"""All routing lanes record turns into voice_context_store (cross-layer recent memory)."""
import types

import voice_context_store
import speech.voice_assistant as va


def test_record_voice_context_writes_user_and_assistant(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_context_store, "_STORE_DIR", str(tmp_path))
    fake = types.SimpleNamespace(current_cfg={"id": "jarvis"})
    va.VoiceAssistant._record_voice_context(fake, "现在几点", "现在是14点05分。", "quick")
    turns = voice_context_store.recent_turns("jarvis", limit=4)
    assert len(turns) == 2
    assert turns[0]["role"] == "user" and turns[0]["content"] == "现在几点"
    assert turns[1]["role"] == "assistant" and turns[1]["content"] == "现在是14点05分。"
    raw = (tmp_path / "jarvis.jsonl").read_text(encoding="utf-8")
    assert '"lane":"quick"' in raw


def test_record_voice_context_skips_wakeup_and_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_context_store, "_STORE_DIR", str(tmp_path))
    fake = types.SimpleNamespace(current_cfg={"id": "jarvis"})
    va.VoiceAssistant._record_voice_context(fake, "voice-assistant-wake-up-2026", "在的，先生。", "agent")
    va.VoiceAssistant._record_voice_context(fake, "打开计算器", "", "agent")
    va.VoiceAssistant._record_voice_context(fake, "", "好的", "agent")
    assert voice_context_store.recent_turns("jarvis", limit=4) == []


def test_record_voice_context_uses_assistant_id_namespace(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_context_store, "_STORE_DIR", str(tmp_path))
    fake = types.SimpleNamespace(current_cfg={"id": "lin-meimei"})
    va.VoiceAssistant._record_voice_context(fake, "在干嘛", "在想你呀。", "action")
    assert len(voice_context_store.recent_turns("lin-meimei", limit=4)) == 2
    assert voice_context_store.recent_turns("jarvis", limit=4) == []
