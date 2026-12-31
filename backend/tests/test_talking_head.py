"""真人口播一键剪辑：剪辑计划与字幕的单元测试。

这部分是**纯逻辑**，不需要 FFmpeg，所以能在沙盒里跑满；真正调用 FFmpeg 的裁切/烧字幕
在沙盒里无法验证（没有 ffmpeg 二进制），代码里已明确标注为未验证部分。
"""
import os
import sys
import unittest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import talking_head as th  # noqa: E402


class SilencePlanningTests(unittest.TestCase):
    def test_no_silence_keeps_whole_clip(self):
        self.assertEqual(th.plan_keep_segments([], 10_000), [(0, 10_000)])

    def test_single_gap_is_padded_on_both_sides(self):
        # 3000-4000ms 是一口气口，两侧各留 200ms → 剪 3200-3800，保留两段
        keeps = th.plan_keep_segments([(3000, 4000)], 10_000, min_gap_ms=180, padding_ms=200)
        self.assertEqual(keeps, [(0, 3200), (3800, 10_000)])

    def test_short_gap_is_not_cut(self):
        # 300ms 的气口，两侧各留 120ms 后只剩 60ms < 180ms 阈值 → 不剪
        keeps = th.plan_keep_segments([(3000, 3300)], 10_000, min_gap_ms=180, padding_ms=120)
        self.assertEqual(keeps, [(0, 10_000)])

    def test_gap_at_start_and_end_is_clamped(self):
        keeps = th.plan_keep_segments([(0, 1000), (9000, 10_000)], 10_000, min_gap_ms=100, padding_ms=100)
        # 开头剪掉 0-900，结尾剪掉 9100-10000，中间完整保留
        self.assertEqual(keeps, [(900, 9100)])

    def test_overlapping_silences_are_merged(self):
        keeps = th.plan_keep_segments([(3000, 4200), (4000, 5000)], 10_000, min_gap_ms=100, padding_ms=100)
        self.assertEqual(keeps, [(0, 3100), (4900, 10_000)])

    def test_short_keeps_between_cuts_are_merged(self):
        """两个很近的气口之间只剩 300ms 的画面：留着只会闪一下，应并进剪切"""
        keeps = th.plan_keep_segments([(2000, 3000), (3100, 4000)], 10_000, min_gap_ms=400, padding_ms=100)
        self.assertEqual(keeps, [(0, 2100), (3900, 10_000)])

    def test_long_enough_keep_is_preserved(self):
        """中间那段够长就保留（不是无脑合并）"""
        keeps = th.plan_keep_segments([(2000, 3000), (3100, 4000)], 10_000, min_gap_ms=100, padding_ms=100)
        self.assertEqual(keeps, [(0, 2100), (2900, 3200), (3900, 10_000)])

    def test_all_silence_falls_back_to_full_clip(self):
        """极端情况：整段被判成静音时，宁可不出效果，也不能把视频剪没"""
        keeps = th.plan_keep_segments([(0, 10_000)], 10_000, min_gap_ms=100, padding_ms=50)
        self.assertEqual(keeps, [(0, 10_000)])

    def test_zero_duration_is_safe(self):
        self.assertEqual(th.plan_keep_segments([(0, 1000)], 0), [])

    def test_cut_ratio_reports_effect_strength(self):
        keeps = [(0, 5000), (6000, 10_000)]
        self.assertAlmostEqual(th.cut_ratio(keeps, 10_000), 0.1, places=3)
        self.assertEqual(th.cut_ratio([], 0), 0.0)

    def test_total_kept_ms(self):
        self.assertEqual(th.total_kept_ms([(0, 3000), (4000, 5000)]), 4000)


class FfmpegCommandTests(unittest.TestCase):
    def test_select_filter_contains_both_streams(self):
        flt = th.build_ffmpeg_select_filter([(0, 2000), (3000, 5000)], fps=30)
        self.assertIn("select=", flt)
        self.assertIn("aselect=", flt)
        self.assertIn("between(t,0.000,2.000)", flt)
        self.assertIn("between(t,3.000,5.000)", flt)
        # 两路都要重排时间戳，否则画面剪短了音轨还是原长
        self.assertIn("setpts", flt)
        self.assertIn("asetpts", flt)

    def test_empty_plan_raises(self):
        with self.assertRaises(ValueError):
            th.build_ffmpeg_select_filter([])

    def test_silencedetect_command_shape(self):
        cmd = th.build_silencedetect_command("in.mp4", noise_db=-30, min_silence_s=0.4)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("silencedetect=noise=-30dB:d=0.4", " ".join(cmd))

    def test_parse_silencedetect_output(self):
        stderr = """
[silencedetect @ 0x1] silence_start: 1.5
[silencedetect @ 0x1] silence_end: 2.25 | silence_duration: 0.75
[silencedetect @ 0x1] silence_start: 5.0
[silencedetect @ 0x1] silence_end: 6.1 | silence_duration: 1.1
"""
        silences = th.parse_silencedetect_output(stderr)
        self.assertEqual([(s.start_ms, s.end_ms) for s in silences], [(1500, 2250), (5000, 6100)])

    def test_parse_unterminated_silence_runs_to_end(self):
        """只有 start 没有 end：说明静音持续到结尾，plan 会把它收敛到片尾"""
        silences = th.parse_silencedetect_output("silence_start: 8.0")
        self.assertEqual(len(silences), 1)
        keeps = th.plan_keep_segments(silences, 10_000, min_gap_ms=100, padding_ms=100)
        self.assertEqual(keeps, [(0, 8100)])

    def test_parse_ignores_noise(self):
        self.assertEqual(th.parse_silencedetect_output("frame=  120 fps=30 unrelated line"), [])


class SubtitleTests(unittest.TestCase):
    def test_srt_timestamp_format(self):
        self.assertEqual(th._srt_timestamp(0), "00:00:00,000")
        self.assertEqual(th._srt_timestamp(3_723_045), "01:02:03,045")

    def test_cues_group_by_length_and_gap(self):
        words = [
            {"text": "今天", "start_ms": 0, "end_ms": 400},
            {"text": "聊聊", "start_ms": 400, "end_ms": 900},
            {"text": "短视频", "start_ms": 900, "end_ms": 1600},
            {"text": "剪辑", "start_ms": 3000, "end_ms": 3400},  # 停顿 1.4s > 600ms → 断句
        ]
        cues = th.group_words_into_cues(words, max_chars=18, max_gap_ms=600)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "今天聊聊短视频")
        self.assertEqual(cues[1]["text"], "剪辑")

    def test_srt_output(self):
        srt = th.build_srt([{"text": "你好", "start_ms": 0, "end_ms": 500},
                            {"text": "世界", "start_ms": 500, "end_ms": 1000}])
        self.assertIn("1\n00:00:00,000 --> 00:00:01,000\n你好世界", srt)

    def test_empty_words_give_empty_srt(self):
        self.assertEqual(th.build_srt([]), "")

    def test_words_remapped_after_cut(self):
        # 剪掉 3000-4000 → 保留 [0,3000) [4000,10000)
        keeps = [(0, 3000), (4000, 10_000)]
        words = [
            {"text": "第一句", "start_ms": 1000, "end_ms": 2000},
            {"text": "被剪的气口", "start_ms": 3300, "end_ms": 3800},   # 落在剪掉的区间 → 丢弃
            {"text": "第二句", "start_ms": 5000, "end_ms": 6000},
        ]
        remapped = th.remap_words_after_cut(words, keeps)
        self.assertEqual([w["text"] for w in remapped], ["第一句", "第二句"])
        self.assertEqual(remapped[0]["start_ms"], 1000)
        # 5000ms 在原片第二段（起点 4000，新起点 3000）→ 新时间轴 4000ms
        self.assertEqual(remapped[1]["start_ms"], 4000)

    def test_remap_with_empty_keeps(self):
        self.assertEqual(th.remap_words_after_cut([{"text": "x", "start_ms": 0, "end_ms": 1}], []), [])


class FillerWordTests(unittest.TestCase):
    """口癖剔除：宁可少剪，也不能把实词剪掉（"那个视频"里的"那个"不是口头禅）"""

    def _words(self, items):
        return [{"text": t, "start_ms": a, "end_ms": b} for t, a, b in items]

    def test_safe_preset_only_cuts_interjections(self):
        words = self._words([("嗯", 0, 200), ("大家", 200, 600), ("好", 600, 800), ("那个", 800, 1100)])
        picked = th.detect_filler_words(words, preset="safe")
        self.assertEqual([p["text"] for p in picked], ["嗯"])

    def test_off_preset_cuts_nothing(self):
        words = self._words([("嗯", 0, 200)])
        self.assertEqual(th.detect_filler_words(words, preset="off"), [])
        self.assertEqual(th.detect_filler_words(words, preset="不存在的档位"), [])

    def test_hedge_word_next_to_pause_is_cut_in_standard(self):
        # "那个"前面有 600ms 停顿 → 多半是在想词
        words = self._words([("视频", 0, 900), ("那个", 1500, 1800), ("咱们", 1800, 2100)])
        picked = th.detect_filler_words(words, preset="standard")
        self.assertEqual([p["text"] for p in picked], ["那个"])
        self.assertEqual(picked[0]["reason"], "停顿旁的口头禅")

    def test_hedge_word_inside_sentence_is_kept(self):
        """实词场景：语流里紧挨着的"那个"不剪（"那个视频"）"""
        words = self._words([("看", 0, 200), ("那个", 220, 520), ("视频", 540, 900)])
        self.assertEqual(th.detect_filler_words(words, preset="standard"), [])
        self.assertEqual(th.detect_filler_words(words, preset="aggressive"), [])

    def test_repeated_hedge_word_is_cut_even_without_pause(self):
        words = self._words([("那个", 300, 550), ("那个", 560, 800), ("视频", 820, 1100)])
        picked = th.detect_filler_words(words, preset="standard")
        self.assertEqual([p["text"] for p in picked], ["那个"])
        self.assertEqual(picked[0]["reason"], "重复的口头禅")

    def test_discourse_markers_only_in_aggressive(self):
        words = self._words([("说完了", 0, 700), ("然后", 1100, 1400), ("我们", 1400, 1700)])
        self.assertEqual(th.detect_filler_words(words, preset="standard"), [])
        self.assertEqual([p["text"] for p in th.detect_filler_words(words, preset="aggressive")], ["然后"])

    def test_long_drawn_out_interjection_is_kept(self):
        """拉长的"嗯～～"带情绪，剪掉像卡帧"""
        words = self._words([("嗯", 0, 1500), ("对", 1600, 1800)])
        self.assertEqual(th.detect_filler_words(words, preset="safe"), [])

    def test_sentence_edges_count_as_pauses(self):
        words = self._words([("那个", 0, 300), ("今天", 320, 700)])
        self.assertEqual([p["text"] for p in th.detect_filler_words(words, preset="standard")], ["那个"])

    def test_filler_spans_have_tighter_padding_than_silence(self):
        fillers = [{"text": "嗯", "start_ms": 1000, "end_ms": 1200, "reason": "语气词"}]
        # 静音余量 120ms，口癖只用 60ms → 区间反向加宽 60ms
        self.assertEqual(th.filler_cut_spans(fillers, padding_ms=120, filler_padding_ms=60), [(940, 1260)])
        # 余量比口癖还小时不加宽
        self.assertEqual(th.filler_cut_spans(fillers, padding_ms=40, filler_padding_ms=60), [(1000, 1200)])

    def test_merge_cut_spans_sorts_and_merges(self):
        merged = th.merge_cut_spans([(3000, 4000)], [(2000, 2500), (3800, 4500)])
        self.assertEqual(merged, [(2000, 2500), (3000, 4500)])

    def test_fillers_do_not_swallow_the_whole_clip(self):
        """极端情况：整段几乎都是口癖 → 放弃口癖剔除，退回"什么都没剪"的原片"""
        words = self._words([("嗯", 0, 200), ("呃", 300, 500)])
        picked = th.detect_filler_words(words, preset="safe")
        spans = th.filler_cut_spans(picked)
        keeps, applied = th.plan_keeps_with_fillers([], spans, 600, min_gap_ms=100, padding_ms=60)
        self.assertEqual(keeps, [(0, 600)])
        self.assertFalse(applied)

    def test_fillers_applied_when_enough_content_remains(self):
        """正常口播：剪掉开头一个"嗯"，剩下的内容足够多 → 采纳"""
        words = self._words([("嗯", 0, 300), ("今天", 400, 3000), ("说", 3000, 3600)])
        spans = th.filler_cut_spans(th.detect_filler_words(words, preset="safe"), padding_ms=120)
        keeps, applied = th.plan_keeps_with_fillers([], spans, 3600)
        self.assertTrue(applied)
        # 口癖 0-300ms，净余量 60ms → 切到 360ms，再扣掉 120ms 的静音余量 → 从 240ms 开始保留
        self.assertEqual(keeps, [(240, 3600)])

    def test_filler_plus_silence_are_both_cut(self):
        silences = [(1500, 2500)]
        words = self._words([("嗯", 0, 250), ("内容", 400, 1500), ("继续", 2500, 3200)])
        spans = th.filler_cut_spans(th.detect_filler_words(words, preset="safe"), padding_ms=120)
        keeps, applied = th.plan_keeps_with_fillers(silences, spans, 3200)
        self.assertTrue(applied)
        # 开头口癖（净余量 60ms）与中间气口（两侧各 120ms）都剪掉
        self.assertEqual(keeps, [(190, 1620), (2380, 3200)])


class OptionPresetTests(unittest.TestCase):
    def test_presets_exist_with_expected_keys(self):
        for name in ("gentle", "standard", "aggressive"):
            opts = th.CUT_PRESETS[name]
            self.assertTrue({"min_gap_ms", "padding_ms", "noise_db", "min_silence_s"} <= set(opts))

    def test_unknown_preset_falls_back_to_standard(self):
        opts = th.resolve_options("我不存在的档位")
        self.assertEqual(opts["preset"], "standard")
        self.assertEqual(opts["padding_ms"], th.CUT_PRESETS["standard"]["padding_ms"])

    def test_overrides_are_clamped_and_reported(self):
        opts = th.resolve_options("standard", {"noise_db": -90, "min_silence_s": 99, "padding_ms": -5})
        self.assertEqual(opts["noise_db"], th.OPTION_BOUNDS["noise_db"][0])
        self.assertEqual(opts["min_silence_s"], th.OPTION_BOUNDS["min_silence_s"][1])
        self.assertEqual(opts["padding_ms"], th.OPTION_BOUNDS["padding_ms"][0])

    def test_overrides_ignore_unknown_and_none(self):
        opts = th.resolve_options("gentle", {"style": "x", "noise_db": None, "padding_ms": 150})
        self.assertNotIn("style", opts)
        self.assertEqual(opts["padding_ms"], 150)
        self.assertEqual(opts["noise_db"], th.CUT_PRESETS["gentle"]["noise_db"])

    def test_garbage_override_does_not_crash(self):
        opts = th.resolve_options("standard", {"padding_ms": "abc"})
        self.assertEqual(opts["padding_ms"], th.CUT_PRESETS["standard"]["padding_ms"])


class CutCommandTests(unittest.TestCase):
    def test_escape_filter_path(self):
        self.assertEqual(th.escape_filter_path("/tmp/a:b/c'd.mp4"), "/tmp/a\\:b/c\\'d.mp4")

    def test_burn_filter_uses_cjk_font(self):
        flt = th.build_subtitle_burn_filter("/app/x/subs.srt")
        self.assertIn("subtitles=filename=", flt)
        self.assertIn("Noto Sans CJK SC", flt)

    def test_cut_command_without_subtitles(self):
        cmd = th.build_cut_command("in.mp4", "out.mp4", [(0, 2000), (3000, 5000)])
        joined = " ".join(cmd)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-filter_complex", cmd)
        self.assertIn("-map [v]", joined)
        self.assertIn("+faststart", cmd)
        self.assertNotIn("subtitles=", joined)
        self.assertEqual(cmd[-1], "out.mp4")

    def test_cut_command_with_subtitles_and_metadata(self):
        cmd = th.build_cut_command(
            "in.mp4", "out.mp4", [(0, 2000)], srt_path="/tmp/s.srt",
            metadata={"ai_generated": "true"},
        )
        joined = " ".join(cmd)
        # 字幕必须挂在重排时间轴之后，否则剪完字幕整体错位
        self.assertRegex(joined, r"setpts=N/\d+/TB,subtitles=")
        self.assertIn("ai_generated=true", joined)

    def test_cut_command_rejects_empty_plan(self):
        with self.assertRaises(ValueError):
            th.build_cut_command("in.mp4", "out.mp4", [])


class WordsToMsTests(unittest.TestCase):
    def test_seconds_are_converted(self):
        words = th.words_to_ms([{"text": "你好", "start": 0.5, "end": 1.25}])
        self.assertEqual(words[0]["start_ms"], 500)
        self.assertEqual(words[0]["end_ms"], 1250)

    def test_ms_passthrough_and_sorting(self):
        words = th.words_to_ms([
            {"text": "b", "start_ms": 900, "end_ms": 1200},
            {"text": "a", "start_ms": 100, "end_ms": 300},
        ])
        self.assertEqual([w["text"] for w in words], ["a", "b"])

    def test_missing_end_gets_default_duration(self):
        words = th.words_to_ms([{"text": "嗯", "start": 1.0}], default_word_ms=150)
        self.assertEqual(words[0]["end_ms"], 1150)

    def test_empty_or_invalid_words_are_dropped(self):
        self.assertEqual(th.words_to_ms([{"text": "  ", "start": 0}]), [])
        self.assertEqual(th.words_to_ms([{"text": "无时间戳"}]), [])
        self.assertEqual(th.words_to_ms(None), [])


class TaskRouterTests(unittest.TestCase):
    """run_task 是队列统一入口：kind 决定跑哪条流水线，老 payload 必须仍然走文案生成"""

    def test_video_kind_routes_to_video_pipeline(self):
        from unittest import mock

        from app import pipeline
        captured = {}

        async def fake_run_pipeline(**kwargs):
            captured.update(kwargs)

        async def boom(**kwargs):
            raise AssertionError("不应该调用真人口播流水线")

        import asyncio
        with mock.patch.object(pipeline, "run_pipeline", fake_run_pipeline), \
                mock.patch.object(pipeline, "run_talking_head", boom):
            asyncio.run(pipeline.run_task({"task_id": "t1", "text": "文案", "style_id": "card_host"}))
        self.assertEqual(captured, {"task_id": "t1", "text": "文案", "style_id": "card_host"})

    def test_talking_head_kind_routes_to_talking_head_pipeline(self):
        from unittest import mock

        from app import pipeline
        captured = {}

        async def fake_run_talking_head(**kwargs):
            captured.update(kwargs)

        async def boom(**kwargs):
            raise AssertionError("不应该调用文案生成流水线")

        import asyncio
        payload = {"kind": "talking_head", "task_id": "t2", "source_id": "abcdefabcdef",
                   "user_id": "u1", "credits_used": 1, "options": {"preset": "standard"},
                   "burn_subtitles": True}
        with mock.patch.object(pipeline, "run_talking_head", fake_run_talking_head), \
                mock.patch.object(pipeline, "run_pipeline", boom):
            asyncio.run(pipeline.run_task(payload))
        self.assertNotIn("kind", captured)   # kind 只用于分派，不能漏进流水线参数
        self.assertEqual(captured["source_id"], "abcdefabcdef")


class SourceLifecycleTests(unittest.TestCase):
    """源片的生命周期：上传落地 → 归属校验 → 允许删除；正被任务使用时拒绝删除"""

    def setUp(self):
        import uuid

        self.uid = uuid.uuid4().hex[:8]
        self.source_id = None

    def tearDown(self):
        from app import talking_head_service

        if self.source_id:
            talking_head_service.delete_source(self.source_id)

    def test_save_and_read_and_delete(self):
        from app import talking_head_service

        meta = talking_head_service.save_source(b"fake-mp4-bytes", "我的口播.mp4", f"user_{self.uid}")
        self.source_id = meta["source_id"]
        self.assertTrue(os.path.exists(talking_head_service.source_path(self.source_id)))
        read_back = talking_head_service.read_meta(self.source_id)
        self.assertEqual(read_back["user_id"], f"user_{self.uid}")
        self.assertEqual(read_back["filename"], "我的口播.mp4")
        self.assertTrue(talking_head_service.delete_source(self.source_id))
        self.assertFalse(os.path.exists(talking_head_service.source_dir(self.source_id)))
        self.assertIsNone(talking_head_service.read_meta(self.source_id))

    def test_invalid_source_id_is_rejected(self):
        from app import talking_head_service

        self.assertIsNone(talking_head_service.read_meta("../../etc/passwd"))
        self.assertIsNone(talking_head_service.read_meta("not-a-hex-id"))
        self.assertFalse(talking_head_service.delete_source("../../etc"))

    def test_unsupported_extension_rejected(self):
        from app import talking_head_service

        with self.assertRaises(talking_head_service.SourceError):
            talking_head_service.save_source(b"x", "voice.mp3", "u1")

    def test_active_task_blocks_deletion(self):
        """正被排队/进行中任务使用的原片不能被删（否则那条任务会莫名失败）"""
        from app import db, talking_head_service

        meta = talking_head_service.save_source(b"bytes", "a.mp4", f"user_{self.uid}")
        self.source_id = meta["source_id"]
        task_id = f"thlive{self.uid}"
        db.create_task_state(task_id)
        db.enqueue_render_task(task_id, {"kind": "talking_head", "task_id": task_id,
                                         "source_id": self.source_id})
        self.assertTrue(db.has_active_task_for_source(self.source_id))

        db.update_task_state(task_id, status="done")
        self.assertFalse(db.has_active_task_for_source(self.source_id))
        self.assertTrue(talking_head_service.delete_source(self.source_id))


class StageProgressTests(unittest.TestCase):
    """stage 是给用户看的"现在做到哪一步"，必须能写能读能清空"""

    def test_stage_roundtrip(self):
        import uuid

        from app import db

        task_id = f"stage{uuid.uuid4().hex[:8]}"
        db.create_task_state(task_id)
        db.update_task_state(task_id, stage="检测气口（静音区间）")
        self.assertEqual(db.get_task_state(task_id)["stage"], "检测气口（静音区间）")
        db.update_task_state(task_id, stage=None, status="done")
        self.assertIsNone(db.get_task_state(task_id)["stage"])


if __name__ == "__main__":
    unittest.main()
