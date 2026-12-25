"""Adaptive, low-latency speech endpointing (frame energy + voiced duration).

Independent implementation inspired by the idea of:
- 20 ms frame energy gate with 3-frame onset confirmation,
- adaptive end-of-speech pause: shorter for short commands (<=0.7 s voiced),
- speculative pre-commit trigger shortly before the pause boundary,
- partial preview cadence while speaking.

Can be used standalone (pure numpy) or its timing helpers can be consulted
by the streaming ASR loop in voice_assistant.
"""

from __future__ import annotations

import os
from collections import deque
from typing import Optional

import numpy as np

FRAME_MS = 20
LOUD_RMS = 350.0          # int16 RMS gate (quiet room mic)
SHORT_VOICED_MS = 700.0   # commands at or below this are "short"


def _env_ms(name: str, default_ms: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
        return value if value > 0 else default_ms
    except Exception:
        return default_ms


# 2026-12-23 trial: 180/240 ms cut Chinese commands mid-sentence ("打开计算器"
# became "打"), and SenseVoice then hallucinated on the truncated clip. Real
# pauses inside Chinese sentences are 200-400 ms, so wait 600/800 ms of true
# silence (measured from the last LOUD frame, not the last text change).
SHORT_PAUSE_MS = _env_ms("JARVIS_ENDPOINT_SHORT_MS", 600.0)
LONG_PAUSE_MS = _env_ms("JARVIS_ENDPOINT_LONG_MS", 800.0)
PRECOMMIT_LEAD_MS = 60.0  # pre-commit starts 60ms before the pause boundary
MIN_VOICED_FRAMES = 5     # <100ms blips are discarded
START_FRAMES = 3          # 3 consecutive loud frames to start utterance
PARTIAL_INTERVAL_FRAMES = 25  # ~500ms between provisional transcripts
MAX_UTTERANCE_MS = 15000.0

_INCOMPLETE_TAIL = ("，", ",", "、", "；", ";", "：", ":", "然后", "还有", "就是", "而且", "但是", "不过", "因为", "所以")


def rms_int16(samples) -> float:
    arr = np.asarray(samples)
    if arr.size == 0:
        return 0.0
    if np.issubdtype(arr.dtype, np.floating):
        arr = arr.astype(np.float32) * 32768.0
    arr = arr.astype(np.float32)
    return float(np.sqrt(np.mean(arr * arr)))


def is_loud(samples, threshold: float = LOUD_RMS) -> bool:
    return rms_int16(samples) >= threshold


def adaptive_pause_seconds(voiced_seconds: float) -> float:
    """Short utterances end after ~600ms of silence, longer ones after ~800ms."""
    if voiced_seconds <= SHORT_VOICED_MS / 1000.0:
        return SHORT_PAUSE_MS / 1000.0
    return LONG_PAUSE_MS / 1000.0


def looks_incomplete(text: str) -> bool:
    """Heuristic guard: don't end early when the transcript clearly trails off."""
    t = (text or "").strip()
    if not t:
        return True
    return t.endswith(_INCOMPLETE_TAIL)


class AdaptiveEndpoint:
    """Pure state machine over consecutive 20 ms int16 mono PCM frames.

    Events emitted by feed(): 'start', 'precommit', 'partial', 'endpoint',
    'discard'. The caller can fetch finalized utterance PCM via audio_int16()
    or get the pre-commit snapshot via precommit_audio_int16().
    """

    def __init__(self, *, frame_ms: int = FRAME_MS, loud_rms: float = LOUD_RMS,
                 short_pause_ms: float = SHORT_PAUSE_MS, long_pause_ms: float = LONG_PAUSE_MS,
                 short_voiced_ms: float = SHORT_VOICED_MS, precommit_lead_ms: float = PRECOMMIT_LEAD_MS,
                 start_frames: int = START_FRAMES, min_voiced_frames: int = MIN_VOICED_FRAMES,
                 partial_interval_frames: int = PARTIAL_INTERVAL_FRAMES,
                 max_utterance_ms: float = MAX_UTTERANCE_MS):
        self.frame_ms = frame_ms
        self.loud_rms = loud_rms
        self.short_pause_ms = short_pause_ms
        self.long_pause_ms = long_pause_ms
        self.short_voiced_ms = short_voiced_ms
        self.precommit_lead_ms = precommit_lead_ms
        self.start_frames = start_frames
        self.min_voiced_frames = min_voiced_frames
        self.partial_interval_frames = partial_interval_frames
        self.max_utterance_ms = max_utterance_ms
        self.pre_roll = deque(maxlen=start_frames + 2)
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.frames: list[np.ndarray] = []
        self.loud_streak = 0
        self.voiced_frames = 0
        self.quiet_frames = 0
        self.precommit_fired = False
        self.precommit_frame_count = 0
        self._precommit_audio: Optional[np.ndarray] = None
        self._partial_counter = 0

    @property
    def voiced_ms(self) -> float:
        return self.voiced_frames * self.frame_ms

    @property
    def pause_limit_frames(self) -> int:
        pause_ms = self.short_pause_ms if self.voiced_ms <= self.short_voiced_ms else self.long_pause_ms
        return max(1, int(round(pause_ms / self.frame_ms)))

    @property
    def precommit_at_frames(self) -> int:
        lead_frames = int(round(self.precommit_lead_ms / self.frame_ms))
        return max(1, self.pause_limit_frames - lead_frames)

    def feed(self, samples) -> list[str]:
        arr = np.asarray(samples)
        if arr.size == 0:
            return []
        loud = rms_int16(arr) >= self.loud_rms
        events: list[str] = []
        if not self.active:
            self.pre_roll.append(arr.copy())
            self.loud_streak = self.loud_streak + 1 if loud else 0
            if self.loud_streak >= self.start_frames:
                self.active = True
                self.frames = list(self.pre_roll)
                self.voiced_frames = self.start_frames
                self.quiet_frames = 0
                self.precommit_fired = False
                self._partial_counter = 0
                events.append("start")
            return events

        self.frames.append(arr.copy())
        if loud:
            self.voiced_frames += 1
            self.quiet_frames = 0
            self._partial_counter += 1
            if self.partial_interval_frames > 0 and self._partial_counter >= self.partial_interval_frames:
                self._partial_counter = 0
                events.append("partial")
        else:
            self.quiet_frames += 1

        if not self.precommit_fired and self.quiet_frames >= self.precommit_at_frames:
            self.precommit_fired = True
            self.precommit_frame_count = len(self.frames)
            self._precommit_audio = np.concatenate(self.frames)
            events.append("precommit")

        if self.quiet_frames >= self.pause_limit_frames:
            if self.voiced_frames < self.min_voiced_frames:
                events.append("discard")
            else:
                events.append("endpoint")
            # Caller is expected to read audio_int16()/precommit audio now.
            self._finished_frames = list(self.frames)
            self.active = False
            self.loud_streak = 0
            self.pre_roll.clear()
            return events

        if self.partial_interval_frames > 0 and self.voiced_ms >= self.max_utterance_ms:
            events.append("endpoint")
            self._finished_frames = list(self.frames)
            self.active = False
            self.loud_streak = 0
            self.pre_roll.clear()
        return events

    def audio_int16(self) -> Optional[np.ndarray]:
        frames = getattr(self, "_finished_frames", None) or (self.frames if self.active else None)
        if not frames:
            return None
        return np.concatenate(frames).astype(np.int16, copy=False)

    def precommit_audio_int16(self) -> Optional[np.ndarray]:
        if self._precommit_audio is None:
            return None
        return self._precommit_audio.astype(np.int16, copy=False)


class VadEndpointTracker:
    """Endpoint decision from Silero VAD speech on/off transitions (pure).

    ``update(speaking, now, has_text)`` is called every audio chunk:
    - speaking=True  → user is talking (saw_speech=True, clears ended state)
    - speaking=False after saw_speech → VAD has already waited its internal
      ``min_silence_duration``; mark the moment as speech-ended.
    Returns True once speech has ended, text exists, and ``hold_s`` of extra
    hold (default 0: trust VAD's own min_silence_duration) has passed.
    """

    def __init__(self, hold_s: float = 0.0):
        self.hold_s = max(0.0, float(hold_s))
        self.reset()

    def reset(self) -> None:
        self.saw_speech = False
        self.ended = False
        self.ended_at = 0.0

    def update(self, speaking: bool, now: float, has_text: bool = True) -> bool:
        if speaking:
            self.saw_speech = True
            self.ended = False
            self.ended_at = 0.0
            return False
        if self.saw_speech and not self.ended:
            self.ended = True
            self.ended_at = float(now)
        if self.ended and has_text and (float(now) - self.ended_at) >= self.hold_s:
            return True
        return False
