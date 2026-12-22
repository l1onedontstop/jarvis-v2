"""Small command queue for speech heard while a turn is still running.

- Normal follow-up commands are queued in order (max 10) instead of dropped.
- Urgent stop/cancel words preempt the current turn immediately.
Purely local logic; voice_assistant owns audio recognition and turn lifecycle.
"""

from __future__ import annotations

import re
import time
from collections import deque
from typing import Optional

from text_normalize import strip_punctuation

MAX_QUEUE = 10

_URGENT_RE = re.compile(
    r"^(?:停|停止|停下|停一下|暂停|别动|住手|取消|取消任务|别做了|算了|不用了|不要了|够了|"
    r"stop|cancel|abort|halt|nevermind|never mind|wait wait|wait)$",
    re.IGNORECASE,
)


def is_urgent_command(text: str) -> bool:
    clean = strip_punctuation((text or "").strip().lower())
    if not clean:
        return False
    if _URGENT_RE.match(clean):
        return True
    # Short phrases beginning with a clear stop word, e.g. "停 别点了"
    return clean.startswith(("停止", "取消任务", "别做了")) and len(clean) <= 8


class TurnQueue:
    def __init__(self, maxlen: int = MAX_QUEUE):
        self.maxlen = maxlen
        self._items: deque[dict] = deque()

    def __len__(self) -> int:
        return len(self._items)

    def __bool__(self) -> bool:
        return bool(self._items)

    def enqueue(self, text: str) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        if is_urgent_command(text):
            return False
        # De-duplicate exact repeated entries (ASR often emits the same tail twice).
        key = strip_punctuation(text.lower())
        if any(strip_punctuation(it["text"].lower()) == key for it in self._items):
            return False
        if len(self._items) >= self.maxlen:
            return False
        self._items.append({"text": text, "ts": time.time()})
        return True

    def pop(self) -> Optional[str]:
        if not self._items:
            return None
        return self._items.popleft()["text"]

    def peek(self) -> Optional[str]:
        return self._items[0]["text"] if self._items else None

    def clear(self) -> None:
        self._items.clear()

    def items(self) -> list[str]:
        return [it["text"] for it in self._items]
