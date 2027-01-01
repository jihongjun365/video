"""官方 SDK 内置审核适配器验证（腾讯云 TMS / 阿里云内容安全；SDK 调用用桩替换，未真实联调）"""
import asyncio
import os
import sys
import types
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import config, content_moderation, moderation_adapters  # noqa: E402


def _fake_tencent_modules(suggestion: str):
    common = types.ModuleType("tencentcloud.common")
    common.credential = types.SimpleNamespace(Credential=lambda *a: object())
    profile_pkg = types.ModuleType("tencentcloud.common.profile")
    client_profile = types.ModuleType("tencentcloud.common.profile.client_profile")
    client_profile.ClientProfile = lambda **kw: object()
    http_profile = types.ModuleType("tencentcloud.common.profile.http_profile")
    http_profile.HttpProfile = lambda **kw: object()
    tms_pkg = types.ModuleType("tencentcloud.tms")
    v = types.ModuleType("tencentcloud.tms.v20201229")
    models = types.ModuleType("tencentcloud.tms.v20201229.models")
    models.TextModerationRequest = lambda: types.SimpleNamespace()
    tms_client = types.ModuleType("tencentcloud.tms.v20201229.tms_client")
    tms_client.TmsClient = lambda *a: types.SimpleNamespace(
        TextModeration=lambda req: types.SimpleNamespace(
            Suggestion=suggestion, Label="Porn" if suggestion != "Pass" else "Normal", Keywords=["样例"]
        )
    )
    top = types.ModuleType("tencentcloud")
    return {
        "tencentcloud": top,
        "tencentcloud.common": common,
        "tencentcloud.common.profile": profile_pkg,
        "tencentcloud.common.profile.client_profile": client_profile,
        "tencentcloud.common.profile.http_profile": http_profile,
        "tencentcloud.tms": tms_pkg,
        "tencentcloud.tms.v20201229": v,
        "tencentcloud.tms.v20201229.models": models,
        "tencentcloud.tms.v20201229.tms_client": tms_client,
    }


def _fake_aliyun_modules(body):
    green = types.ModuleType("alibabacloud_green20220302")
    green.client = types.SimpleNamespace(
        Client=lambda cfg: types.SimpleNamespace(
            text_moderation_plus=lambda req: types.SimpleNamespace(status_code=200, body=body)
        )
    )
    green.models = types.SimpleNamespace(TextModerationPlusRequest=lambda **kw: types.SimpleNamespace(**kw))
    tea = types.ModuleType("alibabacloud_tea_openapi")
    tea.models = types.SimpleNamespace(Config=lambda **kw: types.SimpleNamespace(**kw))
    return {
        "alibabacloud_green20220302": green,
        "alibabacloud_green20220302.client": green.client,
        "alibabacloud_green20220302.models": green.models,
        "alibabacloud_tea_openapi": tea,
        "alibabacloud_tea_openapi.models": tea.models,
    }


class AdapterTests(unittest.TestCase):
    def test_tencent_suggestion_mapping(self):
        with patch.dict(sys.modules, _fake_tencent_modules("Pass")), \
             patch.dict(os.environ, {"TENCENT_SECRET_ID": "id", "TENCENT_SECRET_KEY": "key"}):
            res = moderation_adapters.moderate_tencent("正常口播文案")
            self.assertTrue(res["pass"])
            self.assertEqual(res["provider"], "tencent_tms")

        for suggestion in ("Block", "Review"):
            with patch.dict(sys.modules, _fake_tencent_modules(suggestion)), \
                 patch.dict(os.environ, {"TENCENT_SECRET_ID": "id", "TENCENT_SECRET_KEY": "key"}):
                res = moderation_adapters.moderate_tencent("违规样例")
                self.assertFalse(res["pass"], suggestion)
                self.assertIn(suggestion, res["reason"])

    def test_aliyun_risk_level_and_unrecognized_response(self):
        ok_body = types.SimpleNamespace(data='{"riskLevel":"none","result":[]}')
        with patch.dict(sys.modules, _fake_aliyun_modules(ok_body)), \
             patch.dict(os.environ, {"ALIBABA_CLOUD_ACCESS_KEY_ID": "id", "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "secret"}):
            res = moderation_adapters.moderate_aliyun("正常口播文案")
            self.assertTrue(res["pass"])
            self.assertEqual(res["provider"], "aliyun_green")

        bad_body = types.SimpleNamespace(data='{"riskLevel":"high","labels":["政治实体"]}')
        with patch.dict(sys.modules, _fake_aliyun_modules(bad_body)), \
             patch.dict(os.environ, {"ALIBABA_CLOUD_ACCESS_KEY_ID": "id", "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "secret"}):
            res = moderation_adapters.moderate_aliyun("违规样例")
            self.assertFalse(res["pass"])

        unknown_body = types.SimpleNamespace(data="{}")
        with patch.dict(sys.modules, _fake_aliyun_modules(unknown_body)), \
             patch.dict(os.environ, {"ALIBABA_CLOUD_ACCESS_KEY_ID": "id", "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "secret"}):
            with self.assertRaises(moderation_adapters.ModerationAdapterUnavailable):
                moderation_adapters.moderate_aliyun("未知结构")

    def test_missing_credentials_raise_and_production_config_accepts_builtin(self):
        base = {
            "APP_SECRET_KEY": "b" * 64,
            "ADMIN_EMAILS": "admin@example.com",
            "CORS_ALLOWED_ORIGINS": "https://example.com",
            "CONTENT_MODERATION_API_URL": "",
            "CONTENT_MODERATION_API_KEY": "",
            "MODERATION_PROVIDER": "tencent_tms",
            "TENCENT_SECRET_ID": "id",
            "TENCENT_SECRET_KEY": "key",
        }
        with patch.dict(os.environ, base, clear=False), \
             patch.object(config, "IS_PRODUCTION", True), \
             patch.object(sys, "exit") as exit_mock:
            config.validate_production_config()
            exit_mock.assert_not_called()

        with patch.dict(os.environ, {"TENCENT_SECRET_ID": "", "TENCENT_SECRET_KEY": ""}), \
             patch.object(content_moderation, "PROVIDER", "tencent_tms"):
            self.assertFalse(content_moderation.is_professional_moderation_configured())
            with self.assertRaises(content_moderation.ModerationUnavailable):
                asyncio.run(content_moderation.moderate_text("测试文案"))


if __name__ == "__main__":
    unittest.main()
