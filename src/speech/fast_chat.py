"""Tier 1 optional fast chat model for light, allowlisted conversation.

Only messages explicitly on the ``light_patterns.json`` allowlist and not
flagged as live-data/device actions reach here (``routing.is_obviously_light``).
Uses any OpenAI-compatible chat completions endpoint (DeepSeek, etc.) with
streaming deltas. Fail-open: missing key, network errors, empty or ``[AGENT]``
replies raise ``AgentHandoff`` so the caller falls back to the main brain.

Environment:
  JARVIS_FAST_CHAT_ENABLED    default 0 (dormant; 2026-12-23 user decided not to
                              use Tier 1 — set to 1 explicitly to wake it up)
  JARVIS_FAST_CHAT_API_KEY    required when enabled
  JARVIS_FAST_CHAT_BASE_URL   default https://api.deepseek.com/v1
  JARVIS_FAST_CHAT_MODEL      default deepseek-chat
  JARVIS_FAST_CHAT_MAX_TOKENS default 120
  JARVIS_FAST_CHAT_TIMEOUT_S  default 8
"""

from __future__ import annotations

import os
from typing import Any, Callable, Optional

MARKER = "[AGENT]"

_SYSTEM_PROMPT = (
    "你是贾维斯（JARVIS），先生的桌面语音助手。用简体中文简短、自然、口语化地回答，"
    "最多两句话、总长不超过 50 字；不要使用 markdown、列表、emoji，不要复述用户的话。"
    "如果用户的问题不是单纯闲聊（需要查实时信息、操作电脑、执行任务、写代码、涉及隐私或你不确定），"
    "只输出 [AGENT] 五个字符，不要输出其他任何内容。"
)


class AgentHandoff(Exception):
    """Raised when the fast model declines or fails; caller should use the main brain."""

    def __init__(self, reason: str = "handoff", task: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.task = task


class HandoffFilter:
    """Buffers just enough text to detect a leading ``[AGENT]`` marker.

    Normal replies are released as soon as they diverge from the marker so TTS
    can stream sentence by sentence.
    """

    def __init__(self, marker: str = MARKER):
        self.marker = marker
        self._buf = ""
        self._decided = False

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        if self._decided:
            return piece
        self._buf += piece
        stripped = self._buf.lstrip()
        if stripped.startswith(self.marker):
            raise AgentHandoff("model_requested_agent")
        if self.marker.casefold().startswith(stripped.casefold()):
            return ""  # could still become the marker; keep waiting
        self._decided = True
        out, self._buf = self._buf, ""
        return out

    def flush(self) -> str:
        self._decided = True
        out, self._buf = self._buf, ""
        if out.lstrip().startswith(self.marker):
            raise AgentHandoff("model_requested_agent")
        return out


class FastChat:
    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        client_factory: Optional[Callable[[], Any]] = None,
        enabled: Optional[bool] = None,
    ):
        if enabled is None:
            enabled = os.environ.get("JARVIS_FAST_CHAT_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
        self.enabled = bool(enabled)
        self.api_key = (api_key if api_key is not None else os.environ.get("JARVIS_FAST_CHAT_API_KEY", "")).strip()
        self.base_url = (base_url or os.environ.get("JARVIS_FAST_CHAT_BASE_URL", "")).strip() or "https://api.deepseek.com/v1"
        self.model = (model or os.environ.get("JARVIS_FAST_CHAT_MODEL", "")).strip() or "deepseek-chat"
        try:
            self.max_tokens = int(max_tokens if max_tokens is not None else os.environ.get("JARVIS_FAST_CHAT_MAX_TOKENS", "120"))
        except Exception:
            self.max_tokens = 120
        try:
            self.timeout = float(timeout if timeout is not None else os.environ.get("JARVIS_FAST_CHAT_TIMEOUT_S", "8"))
        except Exception:
            self.timeout = 8.0
        self._client_factory = client_factory
        self._client = None
        # Tier 1 默认休眠（用户 2026-12-23 决定不用）：必须显式 JARVIS_FAST_CHAT_ENABLED=1
        # 且配置了 key 才会启用。
        self.available = bool(self.enabled and (self.api_key or client_factory))

    def is_available(self) -> bool:
        return bool(self.available)

    def _get_client(self):
        if self._client is not None:
            return self._client
        if self._client_factory is not None:
            self._client = self._client_factory()
        else:
            from openai import OpenAI
            self._client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
        return self._client

    def build_messages(self, text: str, context: str = "") -> list[dict]:
        system = _SYSTEM_PROMPT
        if context:
            system = f"{_SYSTEM_PROMPT}\n\n近期对话（仅作参考）：\n{context}"
        return [{"role": "system", "content": system}, {"role": "user", "content": text}]

    @staticmethod
    def _delta_text(chunk: Any) -> str:
        try:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                return ""
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                return ""
            content = getattr(delta, "content", None)
            return str(content or "")
        except Exception:
            return ""

    def stream_reply(
        self,
        text: str,
        *,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_start: Optional[Callable[[], None]] = None,
        on_end: Optional[Callable[[str], None]] = None,
        context: str = "",
    ) -> str:
        """Stream a light reply; raises AgentHandoff before any output if not suitable."""
        if not self.available:
            raise AgentHandoff("fast_chat_unavailable")
        try:
            client = self._get_client()
            stream = client.chat.completions.create(
                model=self.model,
                messages=self.build_messages(text, context=context),
                max_tokens=self.max_tokens,
                temperature=0.6,
                stream=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise AgentHandoff(f"fast_chat_request_failed:{type(exc).__name__}") from None
        filt = HandoffFilter()
        started = False
        parts: list[str] = []

        def _emit(piece: str) -> None:
            nonlocal started
            if not piece:
                return
            if not started:
                started = True
                if on_start:
                    try:
                        on_start()
                    except Exception:
                        pass
            parts.append(piece)
            if on_chunk:
                try:
                    on_chunk(piece)
                except Exception:
                    pass

        try:
            for chunk in stream:
                _emit(filt.feed(self._delta_text(chunk)))
            _emit(filt.flush())
        except AgentHandoff:
            raise
        except Exception as exc:  # noqa: BLE001
            if not started:
                raise AgentHandoff(f"fast_chat_stream_failed:{type(exc).__name__}") from None
        full = "".join(parts).strip()
        if not full:
            raise AgentHandoff("fast_chat_empty")
        if on_end:
            try:
                on_end(full)
            except Exception:
                pass
        return full
