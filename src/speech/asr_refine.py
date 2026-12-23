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


def choose_refined_text(stream_text: str, sense_text: str, voiced_seconds: Optional[float] = None) -> tuple[str, bool]:
    """Pick the final transcript: prefer a non-empty SenseVoice result.

    Guards against SenseVoice hallucinations on truncated/noise clips: when the
    spoken duration is known and the SenseVoice text is far longer than the
    clip can plausibly contain (e.g. 0.1 s of "嗯" → 9 characters), keep the
    streaming text instead.
    """
    stream_clean = (stream_text or "").strip()
    sense_clean = clean_text(sense_text)
    if not sense_clean:
        return stream_clean, False
    if voiced_seconds is not None:
        try:
            voiced = max(0.0, float(voiced_seconds))
        except Exception:
            voiced = 0.0
        s_len, v_len = len(stream_clean), len(sense_clean)
        # Plausible length, tolerant to an energy gate that under-counts voiced
        # time on quiet mics: at least 2x the streaming text (+1), at least 3,
        # or ~12 chars/s of voiced speech + 1.
        max_chars = max(3, int(voiced * 12) + 1, 2 * s_len + 1)
        if v_len > max_chars:
            return stream_clean, False
    return sense_clean, True


# Short utterances that are legitimate commands / confirmation replies.
_ALLOWED_SHORT = {
    "退下", "退下吧", "停", "停下", "停止", "取消", "取消吧", "确认", "确定",
    "好的", "好", "好嘞", "行", "对", "是", "是的", "可以", "不用", "不要",
    "算了", "继续", "几点", "时间", "日期", "锁屏", "静音", "截屏", "截图",
    "音量", "暂停", "播放", "关闭", "打开", "最小化", "最大化", "刷新", "返回",
    "关掉", "退出", "保存", "复制", "粘贴", "全屏", "隐藏", "下一首", "上一首",
    # 附和/反应类短句（交给 quick_actions 本地回应或静默，不再当噪声丢弃）
    "收到", "明白", "懂了", "知道了", "了解", "没问题", "不用了", "没事", "没事了",
    "就这样", "哈哈", "嘿嘿", "呵呵", "确实", "原来如此", "厉害", "不错", "漂亮",
    "完美", "好家伙", "离谱", "不好意思", "抱歉", "对不起", "谢谢", "多谢", "辛苦了",
}

# Pure filler / hallucination outputs seen on noise or echo.
_FILLER_EXACT = {
    "嗯", "恩", "啊", "呃", "哦", "喂", "哎", "诶", "哈", "嘿", "噢", "行吧", "好吧",
    "拜拜", "行啦拜拜", "谢谢", "谢谢啦", "谢谢观看", "对下", "不像", "嗯嗯", "嗯哼",
}
_FILLER_RE = re.compile(r"^(?:嗯|恩|啊|呃|哦|喂|哎|诶|哈|嘿|好的|好吧|行吧|行啦|拜拜|谢谢|对下)+$")


def is_noise_transcript(text: str) -> bool:
    """True for empty/filler/hallucinated ASR outputs that should not be dispatched."""
    t = clean_text(text)
    if not t:
        return True
    compact = re.sub(r"[\s，。！？、,.!?~～…\"'‘’“”：:；;]+", "", t)
    if not compact:
        return True
    if compact in _ALLOWED_SHORT:
        return False
    if compact in _FILLER_EXACT:
        return True
    if _FILLER_RE.fullmatch(compact):
        return True
    if len(compact) <= 2:
        return True
    return False


_WAKE_WORDS = ("贾维斯", "加维斯", "贾维思", "假维斯", "贾维", "jarvis", "javis")


def looks_like_wake_echo(text: str, wake_words) -> bool:
    """True when a short tail after the wake word is just wake-word drift/echo.

    Trial log: "贾维斯 打维斯" → the streaming ASR drifted on "打开…" and the
    tail "打维斯" was dispatched as a command. Anything ≤4 chars that ends in
    the last two syllables of a wake word or is ≥0.5 similar is treated as echo.
    """
    import difflib

    normalized = "".join(
        char.casefold() for char in (text or "")
        if char.isalnum() or "\u4e00" <= char <= "\u9fff"
    )
    if not normalized or len(normalized) > (6 if normalized.isascii() else 4):
        return False
    wakes = []
    for wake_word in wake_words or ():
        w = "".join(
            char.casefold() for char in str(wake_word)
            if char.isalnum() or "\u4e00" <= char <= "\u9fff"
        )
        if w and w not in wakes:
            wakes.append(w)
    if not wakes:
        return False
    if normalized in wakes:
        return True
    for w in wakes:
        if len(w) >= 2 and normalized.endswith(w[-2:]):
            return True
        if len(normalized) >= 2 and w.endswith(normalized):
            return True
        if difflib.SequenceMatcher(None, normalized, w).ratio() >= 0.5:
            return True
    return False


def extract_wake_command(text: str) -> str:
    """Return the command after an explicit wake word, or '' if none.

    Used while Jarvis is busy: only an utterance addressed to Jarvis by name
    may be queued; background chatter and echo are ignored.
    """
    t = (text or "").strip()
    if not t:
        return ""
    low = t.lower()
    pos = -1
    word_len = 0
    for w in _WAKE_WORDS:
        idx = low.find(w)
        if idx >= 0 and (pos < 0 or idx < pos):
            pos, word_len = idx, len(w)
    if pos < 0:
        return ""
    cmd = t[pos + word_len:].strip(" ，,。.！!？?：:、~～")
    if not cmd or is_noise_transcript(cmd):
        return ""
    return cmd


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

    def refine(self, audio_int16: np.ndarray, stream_text: str, sample_rate: int = 16000,
               voiced_seconds: Optional[float] = None) -> dict:
        t0 = time.perf_counter()
        sense = self.recognize(audio_int16, sample_rate=sample_rate)
        final, used = choose_refined_text(stream_text, sense, voiced_seconds=voiced_seconds)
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

    def start(self, audio_int16, stream_text: str, sample_rate: int = 16000,
              voiced_seconds: Optional[float] = None) -> bool:
        if audio_int16 is None or len(audio_int16) == 0 or not stream_text:
            return False
        snapshot = np.array(audio_int16, copy=True)
        text = str(stream_text)
        job = {"stream_text": text, "result": None, "done": threading.Event()}

        def run():
            try:
                try:
                    if voiced_seconds is None:
                        job["result"] = self.refiner.refine(snapshot, text, sample_rate=sample_rate)
                    else:
                        job["result"] = self.refiner.refine(
                            snapshot, text, sample_rate=sample_rate, voiced_seconds=voiced_seconds
                        )
                except TypeError:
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
