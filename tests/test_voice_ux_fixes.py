"""Voice UX fixes from the 2026-12-23 trial: hallucination guards, filler filter,
busy-queue wake requirement, voiced-duration sanity."""
from asr_refine import (
    choose_refined_text,
    extract_wake_command,
    is_noise_transcript,
    looks_like_wake_echo,
)
from speech_endpoint import VadEndpointTracker


def test_vad_endpoint_tracker_transitions():
    t = VadEndpointTracker(hold_s=0.0)
    assert t.update(False, 0.0, False) is False
    assert t.update(True, 0.5, False) is False   # VAD hears speech before ASR text
    assert t.update(True, 1.0, True) is False    # still speaking
    assert t.update(False, 1.6, True) is True    # speech ended + text → endpoint
    assert t.update(False, 1.7, True) is True
    # Noise with text but VAD never heard speech does not trigger VAD endpoint.
    t.reset()
    assert t.update(False, 2.0, True) is False
    # Ended before text exists → fires as soon as text arrives.
    t.update(True, 3.0, False)
    assert t.update(False, 3.6, False) is False
    assert t.update(False, 3.7, True) is True
    # Extra hold delays the endpoint; speaking again clears the ended state.
    t2 = VadEndpointTracker(hold_s=0.3)
    t2.update(True, 0.0, True)
    assert t2.update(False, 1.0, True) is False
    assert t2.update(True, 1.1, True) is False
    assert t2.update(False, 1.5, True) is False
    assert t2.update(False, 1.8, True) is True


def test_choose_refined_text_guards_short_clip_hallucinations():
    # Real improvement on a full short command is still accepted.
    assert choose_refined_text("打开记本", "打开记事本。", voiced_seconds=1.2) == ("打开记事本。", True)
    # 0.1s "嗯" → 9-char SenseVoice hallucination is rejected.
    text, used = choose_refined_text("嗯", "火部三点啊闹钟嗯", voiced_seconds=0.1)
    assert (text, used) == ("嗯", False)
    # 0.23s "行" → "行啦拜拜" is longer than the clip plausibly allows.
    text, used = choose_refined_text("行", "行啦拜拜", voiced_seconds=0.23)
    assert (text, used) == ("行", False)
    # Without voiced info old behaviour stays (tests use it directly).
    assert choose_refined_text("打开记本", "打开记事本。") == ("打开记事本。", True)


def test_is_noise_transcript_filters_fillers_but_keeps_commands():
    for junk in ("嗯", "喂", "行啦拜拜", "不像", "对下", "嗯嗯", "", "。。。", "啊", "  好 吧"):
        assert is_noise_transcript(junk) is True, junk
    for cmd in ("退下", "停下", "取消", "确认", "好的", "对", "行", "几点", "锁屏", "谢谢", "哈哈", "确实", "打开计算器", "算一下五乘以二加四十八"):
        assert is_noise_transcript(cmd) is False, cmd


def test_extract_wake_command_requires_wake_word():
    assert extract_wake_command("贾维斯，打开计算器") == "打开计算器"
    assert extract_wake_command("加维斯 帮我查一下天气") == "帮我查一下天气"
    assert extract_wake_command("Jarvis open notepad") == "open notepad"
    assert extract_wake_command("打开计算器") == ""
    assert extract_wake_command("喂") == ""
    assert extract_wake_command("贾维斯") == ""
    assert extract_wake_command("贾维斯，嗯") == ""


def test_looks_like_wake_echo_guards_wake_drift_tail():
    wakes = ["贾维斯", "贾维思", "加维斯", "贾维", "Jarvis"]
    for echo in ("打维斯", "维斯", "贾维斯", "加维斯", "javis"):
        assert looks_like_wake_echo(echo, wakes) is True, echo
    for real in ("打开计算器", "打开", "算一下五乘以二加四十八", "打开记事本"):
        assert looks_like_wake_echo(real, wakes) is False, real
