#!/usr/bin/env python3
"""Offline A/B evaluation: streaming Zipformer vs SenseVoiceSmall.

Synthesizes a small Chinese command corpus with the local JARVIS MeloTTS voice
(so audio is reproducible and privacy-safe), runs both recognizers on the same
16 kHz audio, computes character error rate (CER) and writes a markdown report.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))
sys.path.insert(0, os.path.join(_ROOT, "src", "speech"))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import soxr  # noqa: E402

SENTENCES = [
    "贾维斯，打开网易云音乐",
    "帮我查一下明天北京的天气",
    "把音量调小一点",
    "给张三发微信说明天下午三点开会",
    "打开记事本",
    "今天星期几",
    "播放周杰伦的晴天",
    "把鼠标移动到屏幕中间",
    "运行Python脚本看看结果",
    "搜索人工智能的最新新闻",
    "打开浏览器并新建标签页",
    "提醒我十分钟后休息",
    "请在设置里关闭自动更新",
    "帮我记一下明天要买牛奶和鸡蛋",
]

MODELS = os.path.join(_ROOT, "models")
ZIPFORMER = os.path.join(MODELS, "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20")
SENSE = os.path.join(MODELS, "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17")


def normalize(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[\s,.!?;:'\"`，。！？；：、‘’“”（）()【】\[\]《》<>~～\-_/\\|]+", "", text)
    return text


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str) -> float:
    r, h = normalize(ref), normalize(hyp)
    if not r:
        return 0.0 if not h else 1.0
    return edit_distance(r, h) / len(r)


def make_tts():
    from speech.assistants.jarvis import tts_melotts_onnx
    with open(os.path.join(_ROOT, "config", "assistants.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    j = [a for a in cfg["assistants"] if a["id"] == "jarvis"][0]
    tts_melotts_onnx.configure(j["tts_configs"]["jarvis_v2_onnx_lang_sch"])
    return tts_melotts_onnx


def make_streaming():
    import sherpa_onnx
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=os.path.join(ZIPFORMER, "tokens.txt"),
        encoder=os.path.join(ZIPFORMER, "encoder-epoch-99-avg-1.onnx"),
        decoder=os.path.join(ZIPFORMER, "decoder-epoch-99-avg-1.onnx"),
        joiner=os.path.join(ZIPFORMER, "joiner-epoch-99-avg-1.onnx"),
        num_threads=2, sample_rate=16000, feature_dim=80,
        decoding_method="greedy_search", provider="cpu",
    )


def recognize_streaming(rec, samples: np.ndarray) -> str:
    stream = rec.create_stream()
    # feed 100ms chunks with padding tail
    padded = np.concatenate([samples.astype(np.float32), np.zeros(8000, dtype=np.float32)])
    for i in range(0, len(padded), 1600):
        stream.accept_waveform(16000, padded[i:i + 1600])
        while rec.is_ready(stream):
            rec.decode_stream(stream)
    return str(rec.get_result(stream) or "").strip()


def main():
    t0 = time.time()
    audio_dir = os.path.join(_ROOT, "data", "asr_ab_audio")
    os.makedirs(audio_dir, exist_ok=True)
    tts = make_tts()
    stream_rec = make_streaming()
    from asr_refine import SenseVoiceRefiner
    refiner = SenseVoiceRefiner(num_threads=2, language="auto")

    rows = []
    for idx, sentence in enumerate(SENTENCES, 1):
        wav_path = os.path.join(audio_dir, f"sentence_{idx:02d}.wav")
        res = tts.synthesize(sentence, output_path=wav_path)
        if not res or not os.path.exists(wav_path):
            rows.append({"sentence": sentence, "error": "tts failed"})
            continue
        data, sr = sf.read(wav_path, dtype="float32")
        if data.ndim > 1:
            data = data[:, 0]
        if sr != 16000:
            data = soxr.resample(data, sr, 16000).astype(np.float32)
        # streaming expects float32 [-1,1]
        t_s = time.perf_counter()
        hyp_stream = recognize_streaming(stream_rec, data)
        ms_stream = (time.perf_counter() - t_s) * 1000
        t_sense = time.perf_counter()
        hyp_sense = refiner.recognize((data * 32768.0).astype(np.int16), sample_rate=16000)
        ms_sense = (time.perf_counter() - t_sense) * 1000
        rows.append({
            "sentence": sentence,
            "stream": hyp_stream, "stream_cer": round(cer(sentence, hyp_stream), 4),
            "sense": hyp_sense, "sense_cer": round(cer(sentence, hyp_sense), 4),
            "stream_ms": round(ms_stream, 1), "sense_ms": round(ms_sense, 1),
            "audio_seconds": round(len(data) / 16000.0, 2),
        })
        print(f"[{idx}/{len(SENTENCES)}] stream={hyp_stream!r} cer={rows[-1]['stream_cer']:.3f} | sense={hyp_sense!r} cer={rows[-1]['sense_cer']:.3f}")

    ok = [r for r in rows if "error" not in r]
    avg_stream = sum(r["stream_cer"] for r in ok) / max(1, len(ok))
    avg_sense = sum(r["sense_cer"] for r in ok) / max(1, len(ok))
    win_sense = sum(1 for r in ok if r["sense_cer"] < r["stream_cer"])
    win_stream = sum(1 for r in ok if r["stream_cer"] < r["sense_cer"])
    exact_stream = sum(1 for r in ok if r["stream_cer"] == 0)
    exact_sense = sum(1 for r in ok if r["sense_cer"] == 0)

    report_dir = os.path.join(_ROOT, "docs")
    os.makedirs(report_dir, exist_ok=True)
    report_path = os.path.join(report_dir, "ASR_AB_REPORT.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("# ASR A/B 测试报告：流式 Zipformer vs SenseVoiceSmall\n\n")
        f.write(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}；耗时 {time.time()-t0:.1f}s\n")
        f.write("- 语料：本地 MeloTTS 合成 14 条常用中英混合指令（同一音频喂给两个识别器）\n")
        f.write("- 指标：字错率 CER = 编辑距离 / 参考文本字数（忽略标点空格，英文不区分大小写）\n\n")
        f.write("## 汇总\n\n")
        f.write("| 指标 | 流式 Zipformer | SenseVoiceSmall |\n|---|---|---|\n")
        f.write(f"| 平均 CER | {avg_stream:.2%} | {avg_sense:.2%} |\n")
        f.write(f"| 完全正确句数 | {exact_stream}/{len(ok)} | {exact_sense}/{len(ok)} |\n")
        f.write(f"| 逐句胜出 | {win_stream} | {win_sense} |\n")
        f.write(f"| 平均耗时 | {sum(r['stream_ms'] for r in ok)/max(1,len(ok)):.1f} ms | {sum(r['sense_ms'] for r in ok)/max(1,len(ok)):.1f} ms |\n\n")
        f.write("## 逐句结果\n\n")
        f.write("| # | 参考文本 | 流式 Zipformer | CER | SenseVoice | CER |\n|---|---|---|---|---|---|\n")
        for i, r in enumerate(rows, 1):
            if "error" in r:
                f.write(f"| {i} | {r['sentence']} | 合成失败 | - | - | - |\n")
                continue
            f.write(f"| {i} | {r['sentence']} | {r['stream']} | {r['stream_cer']:.3f} | {r['sense']} | {r['sense_cer']:.3f} |\n")
        f.write("\n## 结论与集成说明\n\n")
        if avg_sense <= avg_stream:
            f.write(f"- SenseVoiceSmall 平均字错率更低（{avg_sense:.2%} vs {avg_stream:.2%}），"
                    "因此 Jarvis 采用“流式 Zipformer 实时预览/唤醒 + 判停后用 SenseVoice 做二遍复核”的两段式识别。\n")
        else:
            f.write(f"- 本次语料上流式 Zipformer 字错率更低（{avg_stream:.2%} vs {avg_sense:.2%}）；"
                    "二遍复核仍设为可配置开关（VOICE_ASSISTANT_ASR_REFINE=sense_voice|off），可随时关闭。\n")
        f.write("- 说明：TTS 合成音频的发音瑕疵对两个识别器是同样的，CER 用于相对比较；真实人声结果可能有差异。\n")

    result_path = os.path.join(_ROOT, "data", "asr_ab_results.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump({"avg_stream_cer": avg_stream, "avg_sense_cer": avg_sense, "rows": rows},
                  f, ensure_ascii=False, indent=2)
    print(f"\nREPORT={report_path}")
    print(f"AVG stream={avg_stream:.4f} sense={avg_sense:.4f} exact {exact_stream}/{len(ok)} vs {exact_sense}/{len(ok)}")


if __name__ == "__main__":
    main()
