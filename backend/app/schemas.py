"""
Pydantic 请求/响应模型
"""
from typing import Literal, Optional

from pydantic import BaseModel, Field


class GenerateRequest(BaseModel):
    text: str
    style_id: str = "card_host"
    mode_id: Optional[str] = None       # 创作模式（需为 live/partial）
    template_id: Optional[str] = None   # 行业模板（仅用于记录来源与前端回填）
    voice: Optional[str] = None
    speech_rate: float = 1.0  # 语速倍率：0.5~2.0，对应截图里的"1×"调节项
    portrait_id: Optional[str] = None  # 见 /api/upload_portrait，上传人像照片后拿到的引用id
    scene_media_ids: Optional[list[str]] = None  # 见 /api/upload_scene_media，最多10个


class GenerateResponse(BaseModel):
    task_id: str
    credits_used: int = 1
    credits_estimated: bool = False          # True = 动态定价的预扣，跑完会按实测多退少补
    pricing: Optional[dict] = None           # 预扣明细（成本分项 / 售价 / 换算说明）


class BatchGenerateRequest(BaseModel):
    texts: list[str] = Field(..., min_length=1, max_length=10)
    style_id: str = "card_host"
    mode_id: Optional[str] = None
    template_id: Optional[str] = None
    voice: Optional[str] = None
    speech_rate: float = 1.0
    portrait_id: Optional[str] = None
    scene_media_ids: Optional[list[str]] = None


class BatchGenerateResponse(BaseModel):
    task_ids: list[str]
    credits_used: int
    rejected: list[dict]  # [{"index": 0, "reason": "..."}]，未通过审核或格式错误的条目
    credits_estimated: bool = False
    pricing: Optional[dict] = None


class TaskStatus(BaseModel):
    task_id: str
    status: Literal["pending", "running", "done", "failed"]
    video_url: Optional[str] = None
    error: Optional[str] = None
    qc: Optional[dict] = None
    is_real_tts: Optional[bool] = None
    tts_provider: Optional[str] = None
    content_source: Optional[str] = None  # "llm" 或 "heuristic"，仅 hyperframes_explainer 风格会返回
    stage: Optional[str] = None  # 进行中的阶段（检测气口/识别字幕/裁剪合成/质检），结束为 None
    billing: Optional[dict] = None  # 动态定价账单：预扣/实际/退补/成本分项（见 pricing.settle_task）
    media_expired: bool = False     # 成片/源片已按保留期清理：记录还在，文件没了（见 expire_media.py）
    media_expired_at: Optional[float] = None
    mode_id: Optional[str] = None
    template_id: Optional[str] = None
    ai_disclosure: bool = True  # 导出文件默认带显式+隐式AI标识（见 ai_disclosure.py）


class TalkingHeadPlanRequest(BaseModel):
    """真人口播剪辑计划预览的参数。档位优先，逐项覆盖项留空就用档位默认值。"""
    source_id: str
    preset: str = "standard"          # gentle / standard / aggressive
    noise_db: Optional[int] = None    # 低于这个音量算静音，底噪大的录音往上调（-30 之类）
    min_silence_s: Optional[float] = None
    padding_ms: Optional[int] = None  # 气口两侧留多少余量
    min_gap_ms: Optional[int] = None  # 剪完短于这个长度的静音不剪
    # 口癖剔除档位：off / safe(语气词) / standard(+停顿旁的"那个/这个") / aggressive(+话语标记)
    # 识别口癖需要词级时间戳，也就是必须有语音识别；没有时自动跳过并在 qc 里说明
    fillers: Literal["off", "safe", "standard", "aggressive"] = "off"


class TalkingHeadRenderRequest(TalkingHeadPlanRequest):
    burn_subtitles: bool = True       # ASR 不可用时自动降级为"只剪不烧字幕"，并在 qc 里说明原因
    fillers: Literal["off", "safe", "standard", "aggressive"] = "safe"  # 一键成片默认剔语气词


class ExtractRequest(BaseModel):
    share_text: str  # 从抖音/快手/视频号APP分享出来的原始文本（含链接）


class ExtractResponse(BaseModel):
    platform: str
    caption: str
    video_url: Optional[str] = None
    cover_url: Optional[str] = None
    structure: Optional[dict] = None  # 本地启发式结构拆解（非AI语义分析）


class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    access_token: str
    email: str
    credits: int


class UserInfo(BaseModel):
    email: str
    credits: int


class PortraitUploadResponse(BaseModel):
    portrait_id: str
    matting_applied: bool  # True=真实做了RVM抠图；False=模型不可用，直接用原图（降级）


class SceneMediaUploadResponse(BaseModel):
    media_id: str
    count_uploaded: int  # 本次调用一共成功保存了几张（配合截图"0/10"的上限提示）


class CreateOrderRequest(BaseModel):
    package_id: str


class CreateOrderResponse(BaseModel):
    order_id: str
    amount_cents: int
    credits: int
    pay_url: Optional[str] = None  # 支付宝已配置时返回真实支付链接，未配置则为None（走mock_pay测试）


class AdminStats(BaseModel):
    user_count: int
    generation_count: int
    today_generation_count: int
    failed_task_count: int
    paid_order_count: int
    total_revenue_cents: int
    pending_order_count: int


class AdminStatsResponse(AdminStats):
    """管理端统计 + 当前定价口径与实测成本对账（动态定价，第 16 轮）"""
    pricing: Optional[dict] = None
    cost_observed: Optional[dict] = None


class PriceQuoteRequest(BaseModel):
    """下单前试算：给前端显示"预计扣多少积分"（只回积分，不回单价/成本明细）"""
    kind: Literal["text", "talking_head"] = "text"
    text: str = ""
    duration_ms: int = 0


class PriceQuoteResponse(BaseModel):
    credits: int
    credits_estimated: bool
    mode: str
    note: str


class UserUsageStats(BaseModel):
    total_generations: int
    today_generations: int
    credits: int


class RedeemRequest(BaseModel):
    code: str


class RedeemResponse(BaseModel):
    credits_added: int
    total_credits: int


class ExpandSkillRequest(BaseModel):
    skill_id: str
    user_input: str


class ExpandSkillResponse(BaseModel):
    script: str
    expanded: bool  # False=未启用AI扩写(无LLM密钥)，原样返回，前端应提示用户自行完善文案


class ScriptBatchRequest(BaseModel):
    skill_id: str = "lead_generation"
    business: str = ""          # 业务/产品名称
    audience: str = ""          # 目标人群
    selling_points: list[str] = Field(default_factory=list)  # 卖点列表，也接受逗号分隔字符串
    cta: str = ""               # 行动指引（获客钩子）
    count: int = Field(100, ge=1, le=100)
    engine: Literal["template", "llm"] = "template"  # template=确定性骨架组合(非AI)；llm=真实LLM扩写
    llm_prompt: str = ""        # 仅 llm 引擎使用
    exclude: list[str] = Field(default_factory=list)  # 已存在的文案，避免重复生成


class ScriptBatchResponse(BaseModel):
    scripts: list[str]
    source: str                 # "template_combo" | "llm_expand"
    ai_generated: bool          # 如实区分是否 AI 生成
    count: int
    notice: str
    rule_issues: list[str] = Field(default_factory=list)  # 对话规则命中的提示（截断/补CTA/表述规范词）


class ScriptImportRequest(BaseModel):
    raw: str


class ScriptImportResponse(BaseModel):
    texts: list[str]
    skipped: list[dict]
    total: int
    unique: int
