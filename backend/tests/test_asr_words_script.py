"""`scripts/asr_words.py` 的契约测试。

这个脚本是「一键剪辑自动字幕」的唯一入口（`TALKING_HEAD_ASR_CMD` 钩子），
它坏了等于字幕坏了 —— 所以把**输出契约**和**失败退出码**都钉住：
- stdout 只能是 JSON 词表，错误一律走 stderr + 非零退出码；
- 不同 ASR 后端的返回形状要归一化（词级优先，没有词级就降级用整句，不能丢句子）。

真实转写质量无法在这里验证（沙盒没有 faster-whisper 依赖，也没有模型可下载），
这里验证的是"接线正确"，识别效果需要装模型后在部署机上确认。
"""
import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(BACKEND_DIR, "scripts", "asr_words.py")


def _load_script_module():
    spec = importlib.util.spec_from_file_location("asr_words_script", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


asr_words = _load_script_module()


class FakeWord:
    def __init__(self, word, start, end):
        self.word = word
        self.start = start
        self.end = end


class FakeSegment:
    def __init__(self, text, start, end, words=None):
        self.text = text
        self.start = start
        self.end = end
        self.words = words


class SegmentsToWordsTests(unittest.TestCase):
    def test_word_level_seconds_are_kept_and_trimmed(self):
        words = asr_words.segments_to_words([FakeSegment(" 今天聊聊", 0.0, 1.0, [
            FakeWord(" 今天", 0.0, 0.4), FakeWord(" 聊聊", 0.4, 1.0),
        ])])
        self.assertEqual([w["text"] for w in words], ["今天", "聊聊"])
        self.assertEqual(words[0]["start"], 0.0)
        self.assertEqual(words[1]["end"], 1.0)

    def test_missing_end_gets_default_duration(self):
        words = asr_words.segments_to_words([FakeSegment("嗯", 1.0, 2.0, [FakeWord("嗯", 1.0, None)])])
        self.assertAlmostEqual(words[0]["end"], 1.2, places=3)

    def test_falls_back_to_sentence_when_no_word_timestamps(self):
        """没有词级时间戳时不能丢句子 —— 丢一句就是字幕缺一行"""
        words = asr_words.segments_to_words([{"text": "整句降级", "start": 2.0, "end": 3.5}])
        self.assertEqual(words, [{"text": "整句降级", "start": 2.0, "end": 3.5}])

    def test_sorted_by_start_and_empty_items_skipped(self):
        words = asr_words.segments_to_words([
            {"words": [{"word": "后", "start": 2.0, "end": 2.4}]},
            {"words": [{"word": "  ", "start": 1.0, "end": 1.2}, {"word": "前", "start": 0.5, "end": 0.9}]},
        ])
        self.assertEqual([w["text"] for w in words], ["前", "后"])

    def test_empty_input(self):
        self.assertEqual(asr_words.segments_to_words([]), [])
        self.assertEqual(asr_words.segments_to_words(None), [])


class CliContractTests(unittest.TestCase):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = asr_words.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_check_prints_json_and_exits_zero(self):
        code, out, _err = self._run(["--check"])
        self.assertEqual(code, asr_words.EXIT_OK)
        payload = json.loads(out)
        self.assertIn("backends", payload)
        self.assertIn("ready", payload)

    def test_missing_path_is_usage_error(self):
        code, out, err = self._run([])
        self.assertEqual(code, asr_words.EXIT_ENV)
        self.assertEqual(out, "")          # stdout 不能有杂音
        self.assertIn("用法", err)

    def test_missing_file_is_env_error(self):
        code, out, err = self._run(["/tmp/definitely-not-here.wav"])
        self.assertEqual(code, asr_words.EXIT_ENV)
        self.assertEqual(out, "")
        self.assertIn("不存在", err)

    def test_missing_backend_explains_how_to_install(self):
        with mock.patch.object(asr_words, "available_backends", return_value={"faster-whisper": False, "funasr": False}), \
                mock.patch("pathlib.Path.exists", return_value=True):
            code, out, err = self._run(["/tmp/fake.wav"])
        self.assertEqual(code, asr_words.EXIT_ENV)
        self.assertEqual(out, "")
        self.assertIn("pip install faster-whisper", err)

    def test_success_writes_json_to_stdout(self):
        fake = [{"text": "你好", "start": 0.0, "end": 0.4}]
        with mock.patch.object(asr_words, "transcribe", return_value=fake), \
                mock.patch("pathlib.Path.exists", return_value=True):
            code, out, err = self._run(["/tmp/fake.wav"])
        self.assertEqual(code, asr_words.EXIT_OK)
        self.assertEqual(json.loads(out), fake)
        self.assertEqual(err.strip(), "")

    def test_empty_result_is_failure_not_success(self):
        """识别出空词表当成功，会得到"有字幕任务但写不出文件"的怪状态"""
        with mock.patch.object(asr_words, "transcribe", return_value=[]), \
                mock.patch("pathlib.Path.exists", return_value=True):
            code, _out, err = self._run(["/tmp/fake.wav"])
        self.assertEqual(code, asr_words.EXIT_FAILED)
        self.assertIn("没有识别到任何词", err)

    def test_unexpected_error_is_failure_exit_code(self):
        with mock.patch.object(asr_words, "transcribe", side_effect=ValueError("boom")), \
                mock.patch("pathlib.Path.exists", return_value=True):
            code, _out, err = self._run(["/tmp/fake.wav"])
        self.assertEqual(code, asr_words.EXIT_FAILED)
        self.assertIn("boom", err)


if __name__ == "__main__":
    unittest.main()
