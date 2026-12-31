"""
风格 / 模板 / 音色 / 创作模式 / 技能 / 脚本 / 启动数据

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
from fastapi import APIRouter, Depends, Header, HTTPException

from .. import (
    auth,
    batch_factory,
    creation_modes,
    credit_rules,
    db,
    payment,
    templates,
    video_skills,
    voice_catalog,
)
from ..deps import get_current_user
from ..schemas import (
    ExpandSkillRequest,
    ExpandSkillResponse,
    ScriptBatchRequest,
    ScriptBatchResponse,
    ScriptImportRequest,
    ScriptImportResponse,
)
from ..styles import list_styles
from .system import get_system_status

router = APIRouter()


@router.get("/api/video_skills")
def get_video_skills():
    """
    "视频技能"列表——对应"给AI一个说明书"的产品需求。用户选一个场景化的技能
    （产品宣传/个人IP口播/获客引流/品牌故事），只填几个关键词，不用自己写完整文案。
    """
    return {"skills": video_skills.list_skills()}


@router.post("/api/expand_skill", response_model=ExpandSkillResponse)
async def expand_skill(req: ExpandSkillRequest, current_user: dict = Depends(get_current_user)):
    """
    把用户填的几个关键词，按选定技能的"说明书"扩写成完整口播文案。
    这一步不消耗生成额度（只是文案准备阶段，真正生成视频时才扣额度）。
    """
    try:
        result = await video_skills.expand_with_skill(req.skill_id, req.user_input)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ExpandSkillResponse(**result)


@router.post("/api/scripts/generate", response_model=ScriptBatchResponse)
async def generate_scripts(req: ScriptBatchRequest, current_user: dict = Depends(get_current_user)):
    """批量口播文案生成（日产100条场景）：默认确定性模板组合，不消耗生成额度；AI 扩写需显式选择"""
    try:
        return ScriptBatchResponse(**await batch_factory.generate_scripts(req.model_dump()))
    except batch_factory.LLMUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/scripts/import", response_model=ScriptImportResponse)
def import_scripts(req: ScriptImportRequest, current_user: dict = Depends(get_current_user)):
    """批量导入已有文案（TXT 每行一条或 CSV 文案列），自动清洗编号、去重和长度校验"""
    return ScriptImportResponse(**batch_factory.parse_imported_scripts(req.raw))


@router.get("/api/creation_modes")
def get_creation_modes():
    """对应截图里"选择创作方式"那一层，诚实标注每个模式的真实完成度(live/partial/coming_soon)"""
    return {"modes": creation_modes.list_modes()}


@router.get("/api/styles")
def get_styles():
    """风格列表附带积分单价，前端可在按钮上直接显示「本次消耗 X 积分」"""
    styles = list_styles()
    rules = credit_rules.get_rules()
    for item in styles:
        item["credits"] = credit_rules.cost_for(item["style_id"], None)
    return {"styles": styles, "credit_rules": {"default": rules["default"]}}


@router.get("/api/bootstrap")
def bootstrap(authorization: str = Header(None)):
    """前端首屏一次拉取全部目录与状态，减少请求数，避免多点失败。
    带有效 token 时顺便返回用户信息、额度与用量；无 token/失效时只返回公共目录。"""
    data = {
        "styles": list_styles(),
        "templates": templates.list_templates(),
        "skills": video_skills.list_skills(),
        "modes": [m for m in creation_modes.list_modes() if creation_modes.is_available(creation_modes.get_mode(m["mode_id"]))],
        "voices": voice_catalog.list_voices(),
        "system": get_system_status(),
    }
    if authorization and authorization.startswith("Bearer "):
        payload = auth.decode_token(authorization[len("Bearer "):])
        user = db.get_user_by_id(payload["user_id"]) if payload else None
        if user:
            data["user"] = {"email": user["email"], "credits": user["credits"]}
            data["usage"] = db.get_user_usage_stats(user["id"])
            data["packages"] = payment.list_packages()
    return data


@router.get("/api/templates")
def get_templates():
    """P1 行业模板/话术包列表：选模板自动带出推荐风格与模式，减少用户操作"""
    return {"templates": templates.list_templates()}


@router.get("/api/voices")
def get_voices():
    """P2 音色目录：包含中文/粤语/多语种，可通过 VOICE_CATALOG_JSON 追加商业音色"""
    return {"voices": voice_catalog.list_voices()}


