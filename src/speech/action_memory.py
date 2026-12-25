"""Pixel-verified action and sequence memory for jarvis-v2.

Inspired by (but independently implemented from) the idea of remembering
successful UI clicks with a small grayscale fingerprint around the target:
- Single-step cache: command -> click coordinate + 16x16 patch fingerprint.
- Multi-step cache: command -> 2..8 ordered steps, each click step anchored
  to a patch fingerprint, with self-healing failure counters.

Screens are passed in as numpy arrays (H, W[, 3|4]). Frames are referenced by
an opaque frame id (url / hash / file path) stored in a small ring buffer.
"""

from __future__ import annotations

import base64
import json
import math
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

import numpy as np

from safety_guard import is_high_risk_text, verify_visible_change
from text_normalize import normalize_command

GRID = 16               # 16x16 = 256 grayscale samples
MAX_COMMANDS = 200
MAX_VARIANTS = 3
MAX_MAE = 9.0
MIN_STD = 10.0
CLOSE_DELTA = 18
CLOSE_RATIO = 0.85
ALLOWED_ACTIONS = {"click", "double_click", "right_click"}

# Sequence cache constants
SEQ_MAX = 60
SEQ_MIN_STEPS = 2
SEQ_MAX_STEPS = 8
SEQ_MAX_FAILS = 2
SEQ_SAFE_ACTIONS = {"click", "double_click", "right_click", "press", "open", "scroll"}
CLICK_ACTIONS = {"click", "double_click", "right_click"}
SEQ_CLICK_DEDUPE_PX = 20


def _to_gray(image: np.ndarray) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 2:
        return arr.astype(np.float32)
    if arr.ndim == 3:
        if arr.shape[2] >= 3:
            # numpy PIL images are RGB; OpenCV/BGRA ordering differs slightly but
            # luma comparison is still consistent within the same source.
            r = arr[:, :, 0].astype(np.float32)
            g = arr[:, :, 1].astype(np.float32)
            b = arr[:, :, 2].astype(np.float32)
            return (77.0 * r + 150.0 * g + 29.0 * b) / 256.0
        return arr[:, :, 0].astype(np.float32)
    raise ValueError("unsupported image shape")


def sample_patch(image: np.ndarray, nx: float, ny: float) -> Optional[np.ndarray]:
    """Sample a 16x16 luma fingerprint around normalized (0..1000) coords.

    Returns None for flat/blank areas (not a reliable visual anchor).
    """
    gray = _to_gray(image)
    height, width = gray.shape[:2]
    if width <= 0 or height <= 0 or not (0 <= nx <= 1000) or not (0 <= ny <= 1000):
        return None
    half = max(16, int(round(width * 0.01875)))  # 48px window at 1280px wide
    cx = int(round(nx * width / 1000.0))
    cy = int(round(ny * height / 1000.0))
    x0 = max(0, min(width - half * 2, cx - half))
    y0 = max(0, min(height - half * 2, cy - half))
    if x0 < 0 or y0 < 0 or x0 + half * 2 > width or y0 + half * 2 > height:
        return None
    step = (half * 2) / GRID
    xs = x0 + ((np.arange(GRID) + 0.5) * step).astype(np.int32)
    ys = y0 + ((np.arange(GRID) + 0.5) * step).astype(np.int32)
    patch = gray[np.ix_(ys, xs)]
    if float(patch.std()) < MIN_STD:
        return None
    return patch.astype(np.uint8).reshape(-1).copy()


def compare_patch(a: Optional[np.ndarray], b: Optional[np.ndarray]) -> tuple[bool, float]:
    if a is None or b is None or len(a) != len(b):
        return False, 255.0
    diff = np.abs(a.astype(np.float32) - b.astype(np.float32))
    mae = float(diff.mean())
    close = float((diff <= CLOSE_DELTA).mean())
    return bool(mae <= MAX_MAE and close >= CLOSE_RATIO), mae


def _atomic_write_json(path: str, data: Any) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


class FrameStore:
    """Tiny ring buffer of recent screenshots (grayscale copies only)."""

    def __init__(self, capacity: int = 6):
        self.capacity = capacity
        self._frames: "OrderedDict[str, tuple[np.ndarray, int, int]]" = OrderedDict()
        self._lock = threading.Lock()

    def add(self, frame_id: str, image: np.ndarray) -> None:
        if not frame_id or image is None:
            return
        gray = _to_gray(image)
        h, w = gray.shape[:2]
        with self._lock:
            self._frames[frame_id] = (gray, w, h)
            self._frames.move_to_end(frame_id)
            while len(self._frames) > self.capacity:
                self._frames.popitem(last=False)

    def get(self, frame_id: str) -> Optional[tuple[np.ndarray, int, int]]:
        with self._lock:
            item = self._frames.get(frame_id)
            if item is None:
                return None
            self._frames.move_to_end(frame_id)
            return item

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()


def patch_from_frame(frame: Optional[tuple[np.ndarray, int, int]], nx: float, ny: float) -> Optional[np.ndarray]:
    if not frame:
        return None
    gray, w, h = frame
    return sample_patch(gray, nx, ny)


class ActionCache:
    """Single-step command -> coordinate + pixel-verified fingerprint cache."""

    def __init__(self, file_path: Optional[str] = None, frames: Optional[FrameStore] = None,
                 max_commands: int = MAX_COMMANDS, max_variants: int = MAX_VARIANTS):
        self.file_path = file_path
        self.frames = frames or FrameStore()
        self.max_commands = max_commands
        self.max_variants = max_variants
        self.entries: "OrderedDict[str, list[dict]]" = OrderedDict()
        self._save_timer: Optional[threading.Timer] = None
        self._lock = threading.Lock()
        if file_path:
            self._load()

    # ── persistence ──
    def _load(self) -> None:
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return
            for key, items in raw.items():
                if not isinstance(items, list):
                    continue
                valid = []
                for item in items:
                    try:
                        if (
                            item.get("action") in ALLOWED_ACTIONS
                            and math.isfinite(float(item.get("x")))
                            and math.isfinite(float(item.get("y")))
                            and isinstance(item.get("patch"), str)
                        ):
                            buf = np.frombuffer(base64.b64decode(item["patch"]), dtype=np.uint8)
                            if buf.size == GRID * GRID:
                                valid.append({
                                    "action": item["action"],
                                    "x": round(float(item["x"]), 1),
                                    "y": round(float(item["y"]), 1),
                                    "patch": item["patch"],
                                    "buf": buf,
                                    "ts": float(item.get("ts") or time.time()),
                                })
                    except Exception:
                        continue
                if valid:
                    self.entries[str(key)] = valid[: self.max_variants]
        except FileNotFoundError:
            pass
        except Exception:
            pass

    def _serialize(self) -> dict:
        return {
            key: [
                {"action": v["action"], "x": v["x"], "y": v["y"], "patch": v["patch"], "ts": v["ts"]}
                for v in items
            ]
            for key, items in self.entries.items()
        }

    def flush(self) -> None:
        if not self.file_path:
            return
        with self._lock:
            if self._save_timer:
                self._save_timer.cancel()
                self._save_timer = None
            try:
                _atomic_write_json(self.file_path, self._serialize())
            except Exception:
                pass

    def _schedule_save(self) -> None:
        if not self.file_path:
            return
        if self._save_timer:
            self._save_timer.cancel()
        timer = threading.Timer(0.5, self.flush)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    # ── frame handling ──
    def set_frame(self, frame_id: str, image: np.ndarray) -> None:
        self.frames.add(frame_id, image)

    # ── lookup / learn ──
    def match(self, text: str, frame_id: str) -> Optional[dict]:
        key = normalize_command(text)
        if not key:
            return None
        with self._lock:
            items = self.entries.get(key)
            if not items:
                return None
            items = list(items)
        frame = self.frames.get(frame_id)
        if not frame:
            return None
        best = None
        best_mae = float("inf")
        for item in items:
            cur = patch_from_frame(frame, item["x"], item["y"])
            ok, mae = compare_patch(cur, item["buf"])
            if ok and mae < best_mae:
                best_mae, best = mae, item
        if best is None:
            return None
        with self._lock:
            if key in self.entries:
                self.entries.move_to_end(key)
            best["ts"] = time.time()
            self._schedule_save()
        return {"action": best["action"], "x": best["x"], "y": best["y"], "key": key, "mae": best_mae}

    def remember(self, text: str, step: dict, frame_id: str,
                 before_image: Optional[np.ndarray] = None,
                 after_image: Optional[np.ndarray] = None) -> bool:
        """Remember a click. If before/after images are given, the action is
        only remembered when a visible screen change is verified."""
        if not isinstance(step, dict) or step.get("action") not in ALLOWED_ACTIONS:
            return False
        if step.get("verified") is False:
            return False
        key = normalize_command(text)
        if not key:
            return False
        try:
            nx, ny = float(step["x"]), float(step["y"])
        except Exception:
            return False
        if not (0 <= nx <= 1000 and 0 <= ny <= 1000):
            return False
        if before_image is not None and after_image is not None:
            check = verify_visible_change(before_image, after_image)
            if not check["changed"]:
                return False
        frame = self.frames.get(frame_id)
        if not frame:
            return False
        patch = patch_from_frame(frame, nx, ny)
        if patch is None:
            return False
        b64 = base64.b64encode(patch.tobytes()).decode("ascii")
        with self._lock:
            items = [v for v in self.entries.get(key, []) if math.hypot(v["x"] - nx, v["y"] - ny) > 25]
            items.insert(0, {
                "action": step["action"], "x": round(nx, 1), "y": round(ny, 1),
                "patch": b64, "buf": patch, "ts": time.time(),
            })
            items = items[: self.max_variants]
            self.entries[key] = items
            self.entries.move_to_end(key)
            while len(self.entries) > self.max_commands:
                self.entries.popitem(last=False)
            self._schedule_save()
        return True

    def stats(self) -> dict:
        with self._lock:
            variants = sum(len(v) for v in self.entries.values())
            items = [
                {"command": k, "action": v[0]["action"], "count": len(v)}
                for k, v in list(self.entries.items())[-12:]
            ]
        return {"commands": len(self.entries), "variants": variants, "items": items}

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()
            self._schedule_save()


# ── multi-step sequences ─────────────────────────────────────────

def normalize_sequence_key(text: str) -> str:
    if not isinstance(text, str):
        return ""
    if is_high_risk_text(text):
        return ""
    clean = text.strip().lower()
    clean = __import__("re").sub(
        r"[\s,.!?;:'\"`，。！？；：、‘’“”（）()【】\[\]《》<>~～\-_/\\|]+", "", clean
    )
    clean = __import__("re").sub(r"^(?:好的|嗯+|帮我|请你?|给我|麻烦你?)+", "", clean)
    clean = __import__("re").sub(r"(?:一下|吧|呀|啊|呢|好吗|可以吗)+$", "", clean)
    if len(clean) < 2 or len(clean) > 20:
        return ""
    if is_high_risk_text(clean):
        return ""
    # Reject ambiguous/dynamic phrases (this also rejects '打开...' in single-step
    # normalization, so strip a leading open/enter prefix before probing).
    stripped = __import__("re").sub(r"^(?:打开|进入|进|去)", "", clean)
    if len(stripped) >= 2 and normalize_command(stripped) == "" and clean == stripped:
        return ""
    return clean


def describe_step(act: dict) -> str:
    if not isinstance(act, dict):
        return ""
    action = act.get("action")
    if action == "open":
        return f"打开{act.get('text', '')}"
    if action == "press":
        return f"按{act.get('text', '')}"
    if action == "scroll":
        return "向下滚动" if (act.get("dy") or 0) > 0 else "向上滚动"
    if action == "double_click":
        return f"双击({act.get('x')},{act.get('y')})"
    if action == "right_click":
        return f"右键({act.get('x')},{act.get('y')})"
    return f"点击({act.get('x')},{act.get('y')})"


class SequenceCache:
    """Multi-step workflow memory with first-step visual gate and self-healing."""

    def __init__(self, file_path: Optional[str], action_cache: Optional[ActionCache] = None,
                 frames: Optional[FrameStore] = None, max_sequences: int = SEQ_MAX):
        self.file_path = file_path
        self.action_cache = action_cache
        self.frames = frames or (action_cache.frames if action_cache else FrameStore())
        self.max_sequences = max_sequences
        self.entries: "OrderedDict[str, dict]" = OrderedDict()
        self._save_timer: Optional[threading.Timer] = None
        self._lock = threading.Lock()
        if file_path:
            self._load()

    def _load(self) -> None:
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return
            for key, entry in raw.items():
                try:
                    steps_in = entry.get("steps")
                    if not isinstance(steps_in, list) or not (SEQ_MIN_STEPS <= len(steps_in) <= SEQ_MAX_STEPS):
                        continue
                    steps = []
                    ok = True
                    for s in steps_in:
                        act = s.get("act")
                        if not isinstance(act, dict) or act.get("action") not in SEQ_SAFE_ACTIONS:
                            ok = False
                            break
                        item = {
                            "act": act,
                            "max_wait_ms": int(min(1200, max(450, float(s.get("max_wait_ms") or 700)))),
                            "patch": s.get("patch"),
                            "buf": None,
                        }
                        if act["action"] in CLICK_ACTIONS:
                            if not isinstance(item["patch"], str):
                                ok = False
                                break
                            buf = np.frombuffer(base64.b64decode(item["patch"]), dtype=np.uint8)
                            if buf.size != GRID * GRID:
                                ok = False
                                break
                            item["buf"] = buf
                        steps.append(item)
                    if ok:
                        self.entries[str(key)] = {
                            "key": str(key), "steps": steps,
                            "fails": int(entry.get("fails") or 0),
                            "hits": int(entry.get("hits") or 0),
                            "ts": float(entry.get("ts") or time.time()),
                        }
                except Exception:
                    continue
        except FileNotFoundError:
            pass
        except Exception:
            pass

    def _serialize(self) -> dict:
        return {
            k: {
                "steps": [
                    {"act": s["act"], "max_wait_ms": s["max_wait_ms"], **({"patch": s["patch"]} if s.get("patch") else {})}
                    for s in v["steps"]
                ],
                "fails": v.get("fails", 0), "hits": v.get("hits", 0), "ts": v.get("ts", time.time()),
            }
            for k, v in self.entries.items()
        }

    def flush(self) -> None:
        if not self.file_path:
            return
        with self._lock:
            if self._save_timer:
                self._save_timer.cancel()
                self._save_timer = None
            try:
                _atomic_write_json(self.file_path, self._serialize())
            except Exception:
                pass

    def _schedule_save(self) -> None:
        if not self.file_path:
            return
        if self._save_timer:
            self._save_timer.cancel()
        timer = threading.Timer(0.5, self.flush)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def verify_step(self, step: dict, frame_id: str) -> bool:
        buf = step.get("buf")
        if buf is None:
            return True  # non-click steps have no visual anchor
        frame = self.frames.get(frame_id)
        if not frame:
            return False
        cur = patch_from_frame(frame, step["act"]["x"], step["act"]["y"])
        ok, _ = compare_patch(cur, buf)
        return ok

    def match(self, text: str, frame_id: str) -> Optional[dict]:
        """First-step gate: if step 0 anchor doesn't match, return None (no penalty)."""
        key = normalize_sequence_key(text)
        if not key:
            return None
        with self._lock:
            entry = self.entries.get(key)
            if not entry:
                return None
        if not self.verify_step(entry["steps"][0], frame_id):
            return None
        return entry

    def remember(self, text: str, recorded_steps: list[dict]) -> bool:
        """Learn a clean sequence.

        Each recorded step: {'act': {'action':..., 'x':..,'y':..,'text':..,'dy':..},
        'frame_id': frame id before the action, 'elapsed_ms': wait before/around action}.
        """
        if not isinstance(recorded_steps, list) or not (SEQ_MIN_STEPS <= len(recorded_steps) <= SEQ_MAX_STEPS):
            return False
        key = normalize_sequence_key(text)
        if not key:
            return False
        clean_steps = []
        seen_clicks = []
        for rec in recorded_steps:
            if not isinstance(rec, dict):
                return False
            act = rec.get("act")
            if not isinstance(act, dict) or act.get("action") not in SEQ_SAFE_ACTIONS:
                return False
            if rec.get("verified") is False:
                return False
            copy_act = {"action": act["action"]}
            for field in ("text", "dy"):
                if act.get(field) is not None:
                    copy_act[field] = act[field]
            patch = None
            buf = None
            if act["action"] in CLICK_ACTIONS:
                try:
                    x, y = float(act["x"]), float(act["y"])
                except Exception:
                    return False
                if not (0 <= x <= 1000 and 0 <= y <= 1000):
                    return False
                copy_act["x"], copy_act["y"] = round(x, 1), round(y, 1)
                if any(math.hypot(p[0] - x, p[1] - y) <= SEQ_CLICK_DEDUPE_PX for p in seen_clicks):
                    return False  # repeated-coordinate detour/toggle
                seen_clicks.append((x, y))
                frame = self.frames.get(rec.get("frame_id") or "")
                if not frame:
                    return False
                p = patch_from_frame(frame, x, y)
                if p is None:
                    return False
                buf = p
                patch = base64.b64encode(p.tobytes()).decode("ascii")
            elapsed = float(rec.get("elapsed_ms") or 400)
            elapsed = max(0.0, min(10000.0, elapsed))
            max_wait_ms = int(min(1200, max(450, round(elapsed * 1.8))))
            clean_steps.append({"act": copy_act, "max_wait_ms": max_wait_ms, "patch": patch, "buf": buf})
        if not seen_clicks:
            return False  # require at least one visual-anchored click
        with self._lock:
            self.entries[key] = {
                "key": key, "steps": clean_steps, "fails": 0, "hits": 0, "ts": time.time()
            }
            self.entries.move_to_end(key)
            while len(self.entries) > self.max_sequences:
                self.entries.popitem(last=False)
            self._schedule_save()
        return True

    def report(self, key: str, ok: bool) -> None:
        with self._lock:
            entry = self.entries.get(key)
            if not entry:
                return
            if ok:
                entry["fails"] = 0
                entry["hits"] = entry.get("hits", 0) + 1
                entry["ts"] = time.time()
                self.entries.move_to_end(key)
            else:
                entry["fails"] = entry.get("fails", 0) + 1
                if entry["fails"] >= SEQ_MAX_FAILS:
                    self.entries.pop(key, None)
            self._schedule_save()

    def stats(self) -> dict:
        with self._lock:
            return {"sequences": len(self.entries)}

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()
            self._schedule_save()
