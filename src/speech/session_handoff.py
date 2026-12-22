"""Session handoff summaries for long-running voice conversations.

When the Claude Code session is rotated to keep latency low, a short summary
of goals/decisions/open items is written here and injected into the next
session's context so nothing important is lost.
"""

from __future__ import annotations

import os
import time

MAX_HANDOFF_CHARS = 1800

SUMMARY_PROMPT = (
    "请用简洁的中文要点总结我们到目前为止的对话，供下一次新会话无缝接续使用。"
    "包含三部分：1) 用户的目标、偏好和重要背景；2) 已经完成的决定或结果；"
    "3) 尚未完成、待跟进或需要记住的事项。只输出总结正文，不要寒暄，不超过 300 字。"
)


def handoff_path(project_dir: str) -> str:
    return os.path.join(project_dir, "data", "voice_context", "session_handoff.md")


def save_handoff(project_dir: str, summary: str, *, session_id: str = "", turns: int = 0) -> str:
    text = (summary or "").strip()
    if not text:
        return ""
    path = handoff_path(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = text[:MAX_HANDOFF_CHARS]
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"<!-- jarvis session handoff; generated {stamp}; session={session_id}; turns={turns} -->\n"
        f"{text}\n"
    )
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    return path


def load_handoff(project_dir: str, max_chars: int = MAX_HANDOFF_CHARS) -> str:
    path = handoff_path(project_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return ""
    # Strip leading marker comment line if present
    lines = raw.splitlines()
    if lines and lines[0].startswith("<!-- jarvis session handoff"):
        lines = lines[1:]
    text = "\n".join(lines).strip()
    return text[:max_chars]


def clear_handoff(project_dir: str) -> None:
    try:
        os.remove(handoff_path(project_dir))
    except OSError:
        pass
