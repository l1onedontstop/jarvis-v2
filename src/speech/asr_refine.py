"""Second-pass offline ASR refinement (SenseVoiceSmall) for the final utterance.

The streaming recognizer stays in charge of low-latency wake/partial text.
Once an endpoint is detected, the buffered utterance audio can be re-decoded
with the higher-accuracy SenseVoice int8 model before dispatching the command.
Fail-safe: on any error the streaming transcript is kept.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable, Optional

import numpy as np


def clean_text(text: str) -> str:
    """Trim whitespace and drop accidental empty/punctuation-only results."""
    t = (text or "").strip()
    if not t:
        return ""
    if not re.search(r"[\w\u4e00-\u9fff]", t):
        return ""
    return t


def choose_refined_text(stream_text: str, sense_text: str) -> tuple[str, bool]:
    """Pick the final transcript: prefer a non-empty SenseVoice result."""
    stream_clean = (stream_text or "").strip()
    sense_clean = clean_text(sense_text)
    if not sense_clean:
        return stream_clean, False
    return sense_clean, True


class SenseVoiceRefiner:
    def __init__(self, model_dir: Optional[str] = None, *, num_threads: int = 4,
                 language: str = "auto", use_itn: bool = True,
                 recognizer_factory: Optional[Callable[[], object]] = None):
        self.model_dir = model_dir
        self.num_threads = num_threads
        self.language = language
        self.use_itn = use_itn
        self._recognizer = None
        self._factory = recognizer_factory
        self._lock = threading.Lock()
        self._failed = False

    def _load(self):
        if self._recognizer is not None:
            return self._recognizer
        if self._failed:
            return None
        with self._lock:
            if self._recognizer is not None:
                return self._recognizer
            try:
                if self._factory is not None:
                    self._recognizer = self._factory()
                else:
                    import sherpa_onnx
                    model_dir = self.model_dir
                    if not model_dir:
                        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                        model_dir = os.path.join(root, "models", "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17")
                    model = os.path.join(model_dir, "model.int8.onnx")
                    tokens = os.path.join(model_dir, "tokens.txt")
                    if not (os.path.isfile(model) and os.path.isfile(tokens)):
                        raise FileNotFoundError(f"SenseVoice model files missing: {model_dir}")
                    self._recognizer = sherpa_onnx.offline_recognizer.OfflineRecognizer.from_sense_voice(
                        model=model, tokens=tokens, num_threads=self.num_threads,
                        use_itn=self.use_itn, language=self.language,
                    )
            except Exception:
                self._failed = True
                self._recognizer = None
            return self._recognizer

    def recognize(self, audio_int16: np.ndarray, sample_rate: int = 16000) -> str:
        """Return raw SenseVoice text for 16 kHz mono int16/float audio ('' on failure)."""
        try:
            rec = self._load()
            if rec is None or audio_int16 is None or len(audio_int16) == 0:
                return ""
            arr = np.asarray(audio_int16)
            if np.issubdtype(arr.dtype, np.integer):
                arr = arr.astype(np.float32) / 32768.0
            else:
                arr = arr.astype(np.float32)
            if sample_rate != 16000:
                # simple linear resample fallback
                target_len = max(1, int(len(arr) * 16000 / sample_rate))
                arr = np.interp(np.linspace(0, len(arr) - 1, target_len), np.arange(len(arr)), arr).astype(np.float32)
            stream = rec.create_stream()
            stream.accept_waveform(16000, arr)
            rec.decode_stream(stream)
            result = getattr(stream, "result", None)
            text = getattr(result, "text", "") if result is not None else ""
            if not text:
                try:
                    text = rec.get_result(stream).text
                except Exception:
                    text = ""
            return str(text or "").strip()
        except Exception:
            return ""

    def refine(self, audio_int16: np.ndarray, stream_text: str, sample_rate: int = 16000) -> dict:
        t0 = time.perf_counter()
        sense = self.recognize(audio_int16, sample_rate=sample_rate)
        final, used = choose_refined_text(stream_text, sense)
        return {
            "text": final,
            "stream_text": stream_text,
            "sense_text": sense,
            "used_refine": used,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }


class SpeculativeRefiner:
    """Start a SenseVoice refine job speculatively near the end of speech.

    The streaming loop calls start() when silence reaches (pause_limit - 60ms);
    at the real endpoint collect() waits briefly for the job if the streaming
    transcript still matches. Any mismatch falls back to a fresh refine.
    """

    def __init__(self, refiner):
        self.refiner = refiner
        self._lock = threading.Lock()
        self._job = None

    def start(self, audio_int16, stream_text: str, sample_rate: int = 16000) -> bool:
        if audio_int16 is None or len(audio_int16) == 0 or not stream_text:
            return False
        snapshot = np.array(audio_int16, copy=True)
        text = str(stream_text)
        job = {"stream_text": text, "result": None, "done": threading.Event()}

        def run():
            try:
                job["result"] = self.refiner.refine(snapshot, text, sample_rate=sample_rate)
            except Exception:
                job["result"] = None
            finally:
                job["done"].set()

        with self._lock:
            self._job = job
        threading.Thread(target=run, daemon=True, name="asr-refine-precommit").start()
        return True

    def collect(self, stream_text: str, timeout: float = 1.0):
        with self._lock:
            job = self._job
            self._job = None
        if job is None or job["stream_text"] != (stream_text or "").strip():
            return None
        job["done"].wait(timeout=timeout)
        return job["result"]

    def cancel(self) -> None:
        with self._lock:
            self._job = None
