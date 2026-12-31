"""TinyASR 接入的纯逻辑部分验证：强制对齐、配音质检、缺失原生库时的诚实降级"""
import array
import json
import os
import sys
import tempfile
import unittest
import wave

import numpy as np

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import asr_alignment, asr_tinyasr, pipeline, script_builder  # noqa: E402

SCRIPT = "大家好，今天给你介绍一款好用的产品"
ASR_WORDS = [
    {"text": "大家好", "start": 0.10, "end": 0.72},
    {"text": "今天", "start": 0.80, "end": 1.20},
    {"text": "给你", "start": 1.22, "end": 1.52},
    {"text": "介绍", "start": 1.55, "end": 1.95},
    {"text": "一款", "start": 1.98, "end": 2.30},
    {"text": "好用的", "start": 2.32, "end": 2.80},
    {"text": "产品", "start": 2.85, "end": 3.30},
]


class AlignmentTests(unittest.TestCase):
    def test_normalize_keeps_only_spoken_chars(self):
        text, idx = asr_alignment.normalize("大家好，OK 123！")
        self.assertEqual(text, "大家好ok123")
        self.assertEqual(len(idx), len(text))

    def test_align_uses_asr_times_and_keeps_original_text(self):
        words = asr_alignment.align_script_to_words(SCRIPT, ASR_WORDS, total_duration_ms=3600)
        self.assertIsNotNone(words)
        spoken = [c for c in SCRIPT if c.strip() and asr_alignment._keep_char(c)]
        self.assertEqual(len(words), len(spoken))
        # 字幕文字必须来自原文（不是 ASR 转写）
        self.assertEqual("".join(w["text"] for w in words), "".join(spoken))
        # 时间单调不倒退，且落在音频时长内
        prev = -1
        for w in words:
            self.assertGreaterEqual(w["start_ms"], prev)
            self.assertLessEqual(w["end_ms"], 3600)
            prev = w["start_ms"]
        # 「大」是第一句的第一个字，应该接近 0.1s 而不是被平均分到整段
        self.assertLess(words[0]["start_ms"], 300)

    def test_align_tolerates_asr_typos(self):
        typo_words = [dict(w) for w in ASR_WORDS]
        typo_words[0]["text"] = "大姐好"   # 常见同音错字
        typo_words[3]["text"] = "结束"     # 整词识别错
        words = asr_alignment.align_script_to_words(SCRIPT, typo_words, total_duration_ms=3600)
        self.assertIsNotNone(words)
        self.assertEqual(len(words), len([c for c in SCRIPT if asr_alignment._keep_char(c)]))

    def test_empty_asr_returns_none_not_fake_alignment(self):
        self.assertIsNone(asr_alignment.align_script_to_words(SCRIPT, []))
        self.assertIsNone(asr_alignment.align_script_to_words("", ASR_WORDS))

    def test_qa_report_flags_mismatch_and_truncation(self):
        ok = asr_alignment.qa_report(SCRIPT, ASR_WORDS, audio_duration_ms=3600)
        self.assertGreater(ok["similarity"], 0.9)
        self.assertEqual(ok["warnings"], [])

        wrong = asr_alignment.qa_report(SCRIPT, [{"text": "限时优惠", "start": 0.0, "end": 1.0}])
        self.assertLess(wrong["similarity"], asr_alignment.QA_SIMILARITY_WARN)
        self.assertTrue(wrong["warnings"])

        quiet = asr_alignment.qa_report(SCRIPT, ASR_WORDS, audio_duration_ms=9000)
        self.assertTrue(any("静音" in w for w in quiet["warnings"]))

        silent = asr_alignment.qa_report(SCRIPT, [])
        self.assertEqual(silent["similarity"], 0.0)
        self.assertTrue(silent["warnings"])


class NativeBindingTests(unittest.TestCase):
    def test_unavailable_degrades_honestly(self):
        state = asr_tinyasr.describe_state()
        self.assertIn("available", state)
        if not state["available"]:
            with self.assertRaises(asr_tinyasr.ASRUnavailable):
                asr_tinyasr.transcribe_audio("whatever.mp3")

    def test_decode_wav_mono16k_and_resample(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.close()
        try:
            with wave.open(tmp.name, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                samples = (np.sin(np.linspace(0, 20, 48000)) * 12000).astype("<i2")
                wf.writeframes(samples.tobytes())
            pcm = asr_tinyasr._decode_wav_mono16k(tmp.name)
            self.assertIsInstance(pcm, array.array)
            self.assertEqual(len(pcm), 16000)          # 1 秒 48k -> 1 秒 16k
            self.assertLessEqual(max(abs(v) for v in pcm), 1.0)
        finally:
            os.unlink(tmp.name)

    def test_pipeline_falls_back_to_estimated(self):
        result = pipeline._asr_align_scene(SCRIPT, "/nonexistent/audio.mp3", 3600)
        self.assertIsNone(result["words"])
        self.assertEqual(result["mode"], "estimated")
        summary = pipeline._summarize_asr_reports([result["report"]])
        self.assertFalse(summary["enabled"])
        self.assertTrue(summary["notes"])

    def test_summary_reports_worst_similarity(self):
        summary = pipeline._summarize_asr_reports([
            {"similarity": 0.92, "warnings": []},
            {"similarity": 0.41, "warnings": ["差异过大"]},
        ])
        self.assertTrue(summary["enabled"])
        self.assertEqual(summary["min_similarity"], 0.41)
        self.assertEqual(summary["warnings"], ["差异过大"])

    def test_estimate_fallback_still_matches_contract(self):
        estimated = script_builder.estimate_word_timestamps(SCRIPT, total_duration_ms=3600)
        aligned_shape = asr_alignment.align_script_to_words(SCRIPT, ASR_WORDS, total_duration_ms=3600)
        self.assertEqual(set(estimated[0]), set(aligned_shape[0]))


if __name__ == "__main__":
    unittest.main()
