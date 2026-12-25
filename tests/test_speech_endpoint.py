import numpy as np

from speech_endpoint import (
    AdaptiveEndpoint, adaptive_pause_seconds, looks_incomplete, is_loud, rms_int16,
)

FRAME = 320  # 20ms @ 16k


def loud(scale=3000):
    return (np.ones(FRAME, dtype=np.int16) * scale)


def quiet():
    return np.zeros(FRAME, dtype=np.int16)


def soft_noise(rms=100, seed=1):
    rng = np.random.default_rng(seed)
    return rng.normal(0, rms, FRAME).astype(np.int16)


def feed_frames(ep, frames):
    events = []
    for f in frames:
        events.extend(ep.feed(f))
    return events


def test_threshold_helpers():
    assert is_loud(loud()) and not is_loud(soft_noise())
    # 2026-12-23: widened from 180/240ms (cut Chinese commands mid-sentence).
    assert adaptive_pause_seconds(0.4) == 0.6
    assert adaptive_pause_seconds(1.2) == 0.8
    assert looks_incomplete("首先，然后") and looks_incomplete("")
    assert not looks_incomplete("打开记事本")


def test_short_utterance_ends_after_600ms_with_precommit():
    ep = AdaptiveEndpoint()
    frames = [soft_noise()] * 2 + [loud()] * 10 + [quiet()] * 32
    events = feed_frames(ep, frames)
    assert events.count("start") == 1
    assert "precommit" in events
    end_idx = events.index("endpoint")
    # precommit happens 3 frames (60ms) before endpoint
    assert events.index("precommit") == end_idx - 1
    # Still active at 29 quiet frames (580ms), ends at the 30th (600ms).
    ep2 = AdaptiveEndpoint()
    events2 = feed_frames(ep2, [loud()] * 10 + [quiet()] * 29)
    assert "endpoint" not in events2 and ep2.active
    assert "endpoint" in feed_frames(ep2, [quiet()])
    assert ep.loud_rms == 350.0
    audio = ep.audio_int16()
    assert audio is not None and len(audio) >= 10 * FRAME


def test_long_utterance_uses_800ms_pause():
    ep = AdaptiveEndpoint()
    frames = [loud()] * 40 + [quiet()] * 42  # 800ms voiced > 700ms
    events = feed_frames(ep, frames)
    assert events.count("endpoint") == 1
    # Still active after 39 quiet frames (< 40)
    ep2 = AdaptiveEndpoint()
    events2 = feed_frames(ep2, [loud()] * 40 + [quiet()] * 39)
    assert "endpoint" not in events2 and ep2.active
    feed = feed_frames(ep2, [quiet()])
    assert "endpoint" in feed


def test_short_blip_is_discarded():
    ep = AdaptiveEndpoint()
    # 3 loud frames to start, then only 1 more loud = 4 voiced < 5 min -> discard
    events = feed_frames(ep, [loud()] * 4 + [quiet()] * 32)
    assert "discard" in events and "endpoint" not in events


def test_partial_events_during_long_speech():
    ep = AdaptiveEndpoint()
    events = feed_frames(ep, [loud()] * 80)
    assert events.count("start") == 1
    assert events.count("partial") >= 3  # every 25 frames


def test_precommit_audio_available():
    ep = AdaptiveEndpoint()
    feed_frames(ep, [loud()] * 8 + [quiet()] * 28)
    pre = ep.precommit_audio_int16()
    assert pre is not None and len(pre) > 0
