"""
LLM 结构化内容抽取 —— 把一段自由文案，抽取成"知识图解风"渲染需要的结构化内容
{headline, key_point, steps}，替代之前写死的"第1句当标题、第2句当对话气泡"规则。

【设计思路，和 tts.py 一致】
优先尝试调用 LLM；没配置密钥、调用失败、返回格式不对，任何一种情况都
自动回退到启发式规则，不让这一步的失败中断整条生成流程。

【如实说明：当前沙盒环境里这个LLM调用路径没有被真实触发测试过】
本模块需要配置环境变量 OPENAI_API_KEY（和可选的OPENAI_BASE_URL，支持任何
OpenAI兼容接口，包括国内中转/其他厂商的兼容网关）才会真正调用。
这段对话所在的沙盒环境没有配置这个密钥，所以这次只验证了"没配置密钥时能
正确识别并走回退路径、不报错"，没有验证"真的调用LLM拿到结果"这条路径。
部署到你自己的服务器、配置好密钥后，建议先手动跑一次
`python -c "import asyncio; from app.llm_extract import extract_structure; print(asyncio.run(extract_structure('你的测试文案')))"`
确认返回的JSON结构符合预期，再接入主流程。
"""
import json
import os

try:
    from openai import AsyncOpenAI
    _OPENAI_SDK_AVAILABLE = True
except ImportError:
    _OPENAI_SDK_AVAILABLE = False

EXTRACTION_PROMPT = """你是一个把自由文案改写成"知识图解视频"分镜素材的助手。
给定一段中文文案，请提取：
1. headline: 一句不超过10个字的强调标题，概括这段文案最抓人的点
2. key_point: 一句不超过16个字的核心观点（用于信息卡片标题）
3. supporting_point: 一句不超过20个字的补充说明（用于对话气泡）
4. steps: 2到4条不超过16字的要点列表（用于清单展示）

只输出JSON，不要输出任何其他文字，格式严格如下：
{"headline": "...", "key_point": "...", "supporting_point": "...", "steps": ["...", "..."]}

文案：
"""


async def extract_structure(text: str) -> dict | None:
    """
    返回 {"headline", "key_point", "supporting_point", "steps"} 或 None（表示应该用回退规则）
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key or not _OPENAI_SDK_AVAILABLE:
        return None  # 没配置密钥或SDK未安装，调用方应直接走启发式规则回退

    base_url = os.environ.get("OPENAI_BASE_URL")  # 支持兼容网关，留空则用官方默认地址
    model = os.environ.get("OPENAI_EXTRACT_MODEL", "gpt-4o-mini")

    try:
        client = AsyncOpenAI(api_key=api_key, base_url=base_url) if base_url else AsyncOpenAI(api_key=api_key)
        resp = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": EXTRACTION_PROMPT + text}],
            temperature=0.3,
            max_tokens=300,
        )
        raw = resp.choices[0].message.content.strip()
        # 容错：有的模型会在JSON外面包一层```json```代码块，先尝试剥掉
        if raw.startswith("```"):
            raw = raw.strip("`")
            raw = raw[4:] if raw.startswith("json") else raw
        data = json.loads(raw)

        required_keys = {"headline", "key_point", "supporting_point", "steps"}
        if not required_keys.issubset(data.keys()):
            return None  # 返回格式不符合预期，回退到启发式规则，而不是用残缺数据继续
        if not isinstance(data["steps"], list) or not data["steps"]:
            return None

        # LLM 输出常带换行/制表（尤其支持返回多行 JSON 的模型），单行排版元素用不了换行符，
        # Pillow 测量多行文本会直接抛 "can't measure length of multiline text"，这里统一压平
        from .text_layout import single_line

        return {
            "headline": single_line(data["headline"]),
            "key_point": single_line(data["key_point"]),
            "supporting_point": single_line(data["supporting_point"]),
            "steps": [single_line(step) for step in data["steps"] if single_line(step)],
        }
    except Exception:
        # 任何异常（网络、超时、JSON解析失败、API报错）都不让它中断主流程，回退到启发式规则
        return None
