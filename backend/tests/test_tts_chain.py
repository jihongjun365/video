"""
配音降级链验证：为什么没声音 / 每一步失败原因是否被如实记录 / 离线 Piper 兜底是否接上。
"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import pipeline, tts  # noqa: E402


class TTSChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "scene_0.mp3")

    def _run(self, **overrides):
        patches = [
            patch.object(tts, "TTS_PROVIDER", overrides.get("provider", "auto")),
            patch.object(tts, "is_http_tts_configured", lambda: overrides.get("http", False)),
            patch.object(tts, "_EDGE_TTS_AVAILABLE", overrides.get("edge_installed", True)),
            patch.object(tts, "_PIPER_AVAILABLE", overrides.get("piper_installed", False)),
            patch.object(tts, "TTS_REQUIRE_REAL", overrides.get("require_real", False)),
        ]
        for p in patches:
            p.start()
        try:
            return asyncio.run(tts.synthesize_speech("你好世界", self.out))
        finally:
            for p in patches:
                p.stop()

    def test_silence_fallback_records_every_reason(self):
        async def boom(*a, **kw):
            raise RuntimeError("Invalid response status 403")

        with patch.object(tts, "_edge_tts_async", boom):
            res = self._run()
        self.assertFalse(res["is_real_tts"])
        self.assertEqual(res["provider"], "silence_fallback")
        self.assertIn("TTS_API_URL", " ".join(res["attempts"]))       # 网关没配
        self.assertTrue(any("403" in a for a in res["attempts"]))      # edge 的真实错误
        self.assertIn("403", res["tts_error"])                         # 错误要浮到结果里
        self.assertTrue(os.path.exists(res["audio_path"]))

    def test_edge_success_short_circuits(self):
        async def ok(text, out_path, voice, rate):
            with open(out_path, "wb") as f:
                f.write(b"ID3fake")

        with patch.object(tts, "_edge_tts_async", ok), \
             patch.object(tts, "_probe_audio_duration_ms", return_value=2500):
            res = self._run()
        self.assertTrue(res["is_real_tts"])
        self.assertEqual(res["provider"], "edge_tts")
        self.assertIsNone(res["tts_error"])
        self.assertTrue(res["attempts"])  # 前面 http 没配置的原因仍然保留

    def test_piper_offline_fallback_used_when_edge_fails(self):
        async def boom(*a, **kw):
            raise RuntimeError("network unreachable")

        with patch.object(tts, "_edge_tts_async", boom), \
             patch.object(tts, "_piper_sync", return_value=1800) as piper:
            res = self._run(piper_installed=True)
        piper.assert_called_once()
        self.assertTrue(res["is_real_tts"])
        self.assertEqual(res["provider"], "piper")
        self.assertTrue(any("network unreachable" in a for a in res["attempts"]))

    def test_explicit_piper_provider_skips_network_channels(self):
        with patch.object(tts, "_piper_sync", return_value=1500):
            res = self._run(provider="piper", piper_installed=True, http=True)
        self.assertEqual(res["provider"], "piper")
        self.assertEqual(len([a for a in res["attempts"] if "edge-tts" in a]), 0)

    def test_require_real_raises_instead_of_emitting_mute_video(self):
        async def boom(*a, **kw):
            raise RuntimeError("403")

        with patch.object(tts, "_edge_tts_async", boom):
            with self.assertRaises(tts.TTSUnavailable) as ctx:
                self._run(require_real=True)
        self.assertIn("TTS_REQUIRE_REAL", str(ctx.exception))
        self.assertIn("403", str(ctx.exception))

    def test_diagnose_reports_installed_and_model_state(self):
        info = tts.diagnose()
        self.assertIn("edge_tts", info)
        self.assertIn("version", info["edge_tts"])
        self.assertIn("model_present", info["piper"])
        self.assertEqual(info["provider_mode"], tts.TTS_PROVIDER)

    def test_piper_voice_url_mapping(self):
        with patch.object(tts, "PIPER_BASE_URL", "https://hf-mirror.com/rhasspy/piper-voices/resolve/main"):
            url = tts._piper_voice_url("zh_CN-huayan-medium")
        self.assertEqual(url, "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium")

    def test_missing_piper_model_error_is_actionable(self):
        with patch.object(tts, "PIPER_VOICE_DIR", os.path.join(self.tmp, "nope")), \
             patch.object(tts, "_PIPER_AVAILABLE", True):
            with self.assertRaises(RuntimeError) as ctx:
                tts.ensure_piper_voice(allow_download=False)
        self.assertIn("download_piper_voice.sh", str(ctx.exception))

    def test_summary_exposes_provider_and_error(self):
        summary = pipeline._summarize_tts([
            {"provider": "silence_fallback", "is_real_tts": False, "attempts": ["a"], "tts_error": "403"},
            {"provider": "silence_fallback", "is_real_tts": False, "attempts": ["a", "b"], "tts_error": "403"},
        ])
        self.assertFalse(summary["is_real"])
        self.assertEqual(summary["provider"], "silence_fallback")
        self.assertEqual(summary["attempts"], ["a", "b"])
        self.assertEqual(summary["error"], "403")
        self.assertEqual(summary["scenes"], 2)


if __name__ == "__main__":
    unittest.main()
