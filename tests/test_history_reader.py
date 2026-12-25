"""ClaudeCodeHistoryReader Windows paths + recursive Obsidian/memory search."""
import datetime
import json
import os

import history_reader as hr


def test_project_hash_matches_claude_code_directory_names():
    assert hr._claude_project_hash(r"D:\Jarvis\jarvis-v2") == "D--Jarvis-jarvis-v2"
    assert hr._claude_project_hash(r"C:\Users\L1one") == "C--Users-L1one"
    assert hr._claude_project_hash("/Users/foo/bar") == "-Users-foo-bar"
    assert hr._claude_project_hash("") == ""


def test_reader_respects_config_dir_and_reads_session(monkeypatch, tmp_path):
    projects = tmp_path / "projects" / "D--Jarvis-jarvis-v2"
    projects.mkdir(parents=True)
    session = projects / "s1.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "打开计算器"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "好的，先生。"}]}},
        {"type": "user", "message": {"role": "user", "content": "voice-assistant-wake-up-2026"}},
    ]
    session.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    r = hr.ClaudeCodeHistoryReader("jarvis", project_dir=r"D:\Jarvis\jarvis-v2")
    assert r.is_available() is True
    turns = r.recent_turns(limit=4)
    assert {"role": "user", "content": "打开计算器"} in turns
    assert {"role": "assistant", "content": "好的，先生。"} in turns
    assert all("wake-up" not in t["content"] for t in turns)
    # Session keyword fallback finds content in the right directory.
    monkeypatch.setattr(hr, "_OBSIDIAN_VAULT", str(tmp_path / "no-vault"))
    hits = r.search_memory("计算器", limit=3)
    assert any("打开计算器" in h for h in hits)


def test_missing_sessions_dir_not_falsely_available(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    r = hr.ClaudeCodeHistoryReader("jarvis", project_dir=r"D:\Jarvis\jarvis-v2")
    assert r.is_available() is False


def test_search_memory_recurses_into_obsidian_subfolders(monkeypatch, tmp_path):
    vault = tmp_path / "Vault"
    (vault / "00-个人").mkdir(parents=True)
    (vault / "00-个人" / "偏好-咖啡.md").write_text("# 偏好\n先生喜欢喝手冲咖啡，不加糖。\n", encoding="utf-8")
    (vault / "其他.md").write_text("无关内容", encoding="utf-8")
    monkeypatch.setattr(hr, "_OBSIDIAN_VAULT", str(vault))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    r = hr.ClaudeCodeHistoryReader("jarvis", project_dir=r"D:\Jarvis\jarvis-v2")
    hits = r.search_memory("我喜欢喝什么咖啡", limit=3)
    assert hits and "手冲咖啡" in hits[0]


def test_search_memory_reads_claude_memory_dir(monkeypatch, tmp_path):
    mem = tmp_path / "projects" / "C--Users-L1one" / "memory"
    mem.mkdir(parents=True)
    (mem / "coffee-pref.md").write_text("---\nname: coffee-pref\n---\n先生喜欢手冲咖啡，不加糖。\n", encoding="utf-8")
    monkeypatch.setattr(hr, "_OBSIDIAN_VAULT", str(tmp_path / "no-vault"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    r = hr.ClaudeCodeHistoryReader("jarvis", project_dir=r"D:\Jarvis\jarvis-v2")
    hits = r.search_memory("咖啡", limit=3)
    assert hits and "coffee-pref.md" in hits[0] and "手冲咖啡" in hits[0]
