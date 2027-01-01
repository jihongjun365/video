"""
健康检查 / 系统状态 / 队列 / 配音自检 / 管理端统计

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
import os
import shutil

from fastapi import APIRouter, Depends

from .. import (
    ai_disclosure,
    config,
    content_moderation,
    credit_rules,
    db,
    dialog_rules,
    pricing,
    quota_rules,
    redeem_rules,
    tts,
)
from ..deps import get_current_user, require_admin
from ..schemas import (
    AdminStats,
    AdminStatsResponse,
)

router = APIRouter()


@router.get("/api/queue/status")
def queue_status():
    """实时排队占用，供前端批量工厂自动分批与限速（不绕过后端保护）"""
    return {
        "active": db.active_task_count(),
        "max_queued": config.get_max_queued_tasks(),
        "max_concurrent": config.get_max_concurrent_renders(),
        "batch_texts_limit": 10,
    }


@router.get("/api/admin/stats", response_model=AdminStatsResponse)
def get_admin_stats(current_user: dict = Depends(require_admin)):
    # 定价口径 + 实测成本对账一起返回：管理端首页就能看出"这次改价到底是赚是亏"，
    # 不用再去翻日志。AdminStats 是白名单模型，所以定价放在额外字段里，避免污染原有契约。
    stats = AdminStats(**db.admin_stats())
    return AdminStatsResponse(
        **stats.model_dump(),
        pricing=pricing.describe(),
        cost_observed=pricing.observed(),
    )


@router.get("/api/system/status")
def get_system_status():
    """如实暴露当前内容审核/TTS/AI标识的真实状态，前端据此提示用户，不静默降级"""
    return {
        "moderation_provider": content_moderation.get_provider_name(),
        "moderation_professional": content_moderation.is_professional_moderation_configured(),
        "moderation_warning": None if content_moderation.is_professional_moderation_configured() else content_moderation.FALLBACK_WARNING,
        "tts_provider": "http_tts" if tts.is_http_tts_configured() and tts.TTS_PROVIDER in ("auto", "http") else (
            "piper" if tts.PIPER_VOICE and tts.piper_ready() else "edge_tts"
        ),
        "tts": tts.diagnose(),
        "ai_disclosure_text": ai_disclosure.DISCLOSURE_TEXT,
        "ai_provider_code": ai_disclosure.get_provider_code(),
        "max_concurrent_renders": config.get_max_concurrent_renders(),
        "max_queued_tasks": config.get_max_queued_tasks(),
        "max_active_tasks_per_user": config.get_max_active_tasks_per_user(),
        "worker_mode": config.get_worker_mode(),
        "render_queue": db.queue_stats(),
        "quota_rules": quota_rules.get_rules(),
        "credit_rules": credit_rules.get_rules(),
        "redeem_rules": redeem_rules.get_rules(),
        "dialog_rules": dialog_rules.get_rules(),
    }


@router.get("/api/health")
def health():
    return {"ok": True, "ai_disclosure": ai_disclosure.DISCLOSURE_TEXT}


@router.get("/api/tts/status")
def get_tts_status():
    """
    配音能力静态探测：哪些渠道已配置/已安装、Piper 模型是否就位。
    用于回答「为什么生成的视频没有声音」——先看这里，再跑 /api/tts/test。
    """
    return tts.diagnose()


@router.post("/api/tts/test")
def test_tts(current_user: dict = Depends(get_current_user)):
    """
    真实合成一小段测试语音，返回实际使用的渠道 + 每一步失败原因。
    不扣额度、不落库，只写临时文件后删除。
    """
    import asyncio
    import tempfile

    tmp_dir = tempfile.mkdtemp(prefix="tts_test_")
    out_path = os.path.join(tmp_dir, "test.mp3")
    try:
        result = asyncio.run(tts.synthesize_speech("这是一段配音测试，用于确认内容是否正常。", out_path))
        return {
            "provider": result.get("provider"),
            "is_real_tts": result.get("is_real_tts"),
            "duration_ms": result.get("duration_ms"),
            "attempts": result.get("attempts"),
            "tts_error": result.get("tts_error"),
            "hint": None if result.get("is_real_tts") else (
                "所有真实配音渠道都失败，正式任务会产出静音视频。"
                "请按 attempts 里的原因处理：升级 edge-tts 需可访问微软语音服务；"
                "或配置 TTS_API_URL/TTS_API_KEY；或启用本地 Piper 离线配音。"
            ),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
