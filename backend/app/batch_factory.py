"""
批量口播文案工厂（日产 100 条获客视频的核心能力）。

产品目标：用户只填「业务 / 人群 / 卖点 / 数量」，后端一次性产出最多 100 篇
结构不同、可直接排产的口播文案，并支持把 100 条已有文案从 TXT/CSV 一键导入清洗。

【诚实性说明】
默认引擎 `template` 是**基于人工编写的话术骨架做确定性组合，不是 AI 生成**，
返回值明确标注 `source="template_combo"` / `ai_generated=False`；
只有用户显式选择 `engine="llm"` 且服务端配置了 OPENAI_API_KEY 时才真实调用 LLM，
未配置直接 503 报错，绝不假装扩写。所有文案都不包含绝对化/功效承诺用语。
"""
import asyncio
import csv
import io
import os
import re

from . import dialog_rules, text_layout, video_skills

MAX_SCRIPTS = 100
MAX_SCRIPT_LENGTH = 600
LLM_BATCH_LIMIT = 10

DEFAULT_BUSINESS = "本地服务"
DEFAULT_AUDIENCE = "正在找靠谱服务商的朋友"
DEFAULT_POINTS = ["先问清需求再给方案", "把服务流程讲透明", "售后有人跟进"]
DEFAULT_CTA = "评论区留言【想了解】或私信我"

# 获客口播骨架：8 种开场 × 6 种论证 × 4 种行动指引 × 多卖点轮换 = 上百种不重复组合
LEAD_HOOKS = [
    "如果你是{audience}，这条建议看完。",
    "{audience}注意了，做{business}最容易踩的坑，其实不是价格。",
    "为什么同样做{business}，有人能持续收到咨询，你却总在等？",
    "先别急着比价，给{audience}分享一个挑{business}的实用思路。",
    "做{business}怕的不是花钱，而是花了钱还没解决实际问题。",
    "我见过不少{audience}，一开始就把{business}的顺序搞反了。",
    "今天只讲一件事：{audience}该怎么判断{business}靠不靠谱。",
    "给{audience}提个醒，选{business}之前先确认这三个细节。",
]

LEAD_BODIES = [
    "我们做{business}时，最该先把「{point}」这件事理清楚，后面沟通才不会反复返工。",
    "很多人忽略「{point}」，但这恰恰是{audience}最该先确认的部分。",
    "把「{point}」讲明白，客户不用你反复解释，自己就能判断值不值得聊。",
    "关于「{point}」，有个简单原则：先说清楚能帮对方解决什么，再谈其他。",
    "「{point}」不是加分项，而是{audience}愿不愿意进一步沟通的关键。",
    "建议{audience}从「{point}」开始验证，小步试一次，比一次性投入更稳妥。",
]

LEAD_CTAS = [
    "{cta}，我把整理好的核对清单发给你参考。",
    "想看具体怎么落地，{cta}。",
    "如果这条对你有用，{cta}，先说说你的情况再给建议。",
    "需要的话{cta}，我们先把需求对清楚。",
]

# 产品宣传骨架：复用同一套可组合机制，话术换成带货视角
PROMO_HOOKS = [
    "在挑{business}的朋友，先花 20 秒看这条。",
    "{audience}如果正在对比{business}，这几个细节别漏掉。",
    "买{business}之前，先确认自己真正需要的是哪一点。",
    "不是所有{business}都适合{audience}，先看使用场景。",
]
PROMO_BODIES = [
    "这款{business}在「{point}」上做得比较扎实，日常用起来省心不少。",
    "对{audience}来说，「{point}」往往比花哨功能更实用。",
    "我们重点看「{point}」：能不能讲清楚、用得顺、后续有人管。",
    "如果「{point}」正好是你关心的，可以再往下了解一下。",
]
PROMO_CTAS = [
    "{cta}，发你一份参数对比。",
    "想了解细节，{cta}。",
    "拿不准要不要入手，{cta}，先帮你对一下需求。",
]


class LLMUnavailable(Exception):
    """显式要求 AI 扩写但未配置真实 LLM 时抛出，由路由转成 503"""


def _clean_list(values: list[str] | str | None, fallback: list[str]) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[,，、;\n]+", values)
    items = [str(v).strip() for v in (values or []) if str(v).strip()]
    return items or fallback


def _dedupe(texts: list[str]) -> list[str]:
    seen, out = set(), []
    for t in texts:
        key = re.sub(r"\s+", "", t)
        if key and key not in seen:
            seen.add(key)
            out.append(t)
    return out


def generate_template_scripts(
    count: int,
    business: str = "",
    audience: str = "",
    selling_points: list[str] | str | None = None,
    cta: str = "",
    skill_id: str = "lead_generation",
    exclude: list[str] | None = None,
) -> list[str]:
    """确定性组合生成 1~100 篇不重复口播文案；不含任何 AI 生成宣称"""
    count = max(1, min(MAX_SCRIPTS, int(count)))
    biz = (business or "").strip() or DEFAULT_BUSINESS
    aud = (audience or "").strip() or DEFAULT_AUDIENCE
    points = _clean_list(selling_points, DEFAULT_POINTS)
    cta_text = (cta or "").strip() or DEFAULT_CTA

    if skill_id == "product_promo":
        hooks, bodies, ctas = PROMO_HOOKS, PROMO_BODIES, PROMO_CTAS
    else:
        hooks, bodies, ctas = LEAD_HOOKS, LEAD_BODIES, LEAD_CTAS

    excluded = set(re.sub(r"\s+", "", x) for x in (exclude or []))
    # 组合空间远大于 100，用递增 offset 跳过被排除项，保证尽量给足 count 条
    results: list[str] = []
    seen = set(excluded)
    for i in range(count * 8 + len(excluded)):
        if len(results) >= count:
            break
        hook = hooks[(i // (len(bodies) * len(ctas)) + i) % len(hooks)]
        body = bodies[(i // len(ctas) + i // len(hooks)) % len(bodies)]
        point = points[(i // 2 + i // len(hooks)) % len(points)]
        tail = ctas[(i + i // len(points)) % len(ctas)]
        values = {"business": biz, "audience": aud, "point": point, "cta": cta_text}
        script = "".join([
            hook.format(**values),
            body.format(**values),
            tail.format(**values),
        ]).strip()
        if len(script) > MAX_SCRIPT_LENGTH:
            script = script[:MAX_SCRIPT_LENGTH].rstrip("，。；、 ")
        key = re.sub(r"\s+", "", script)
        if key and key not in seen:
            seen.add(key)
            results.append(script)
    return results


async def generate_scripts(payload: dict) -> dict:
    """
    返回 {"scripts", "source", "ai_generated", "count", "notice"}
    engine=llm 时真实调用 video_skills.expand_with_skill，未配置则抛 LLMUnavailable。
    """
    engine = payload.get("engine", "template")
    count = int(payload.get("count", 100))
    if count < 1 or count > MAX_SCRIPTS:
        raise ValueError(f"数量需在 1~{MAX_SCRIPTS} 之间")
    skill_id = payload.get("skill_id") or "lead_generation"
    video_skills.get_skill(skill_id)  # 未知技能直接 ValueError -> 400

    if engine == "llm":
        if count > LLM_BATCH_LIMIT:
            raise ValueError(f"AI 扩写单次最多 {LLM_BATCH_LIMIT} 条；日产100条请用「模板组合」引擎")
        if not (os.environ.get("OPENAI_API_KEY") and video_skills._OPENAI_SDK_AVAILABLE):
            raise LLMUnavailable("服务端未配置 OPENAI_API_KEY，无法进行真实 AI 扩写；请改用「模板组合」引擎")

        user_input = text_layout.sanitize_text(payload.get("llm_prompt") or "") or " ".join(filter(None, [
            f"业务：{text_layout.sanitize_text(payload.get('business', ''))}",
            f"目标人群：{text_layout.sanitize_text(payload.get('audience', ''))}",
            "卖点：" + "、".join(_clean_list(payload.get("selling_points"), [])),
        ]))
        sem = asyncio.Semaphore(3)

        rule_suffix = dialog_rules.build_prompt_suffix()

        async def one(idx: int) -> str | None:
            async with sem:
                # 通过轻微差异化提示，让同批多条角度不同；同时带上运营配置的对话规则
                prompt = (
                    f"{user_input}（请从第 {idx + 1} 个不同角度写一条口播文案，不重复）\n\n{rule_suffix}"
                )
                res = await video_skills.expand_with_skill(skill_id, prompt)
                return res["script"] if res.get("expanded") else None

        raw = await asyncio.gather(*(one(i) for i in range(count)))
        scripts = _dedupe([s.strip()[:MAX_SCRIPT_LENGTH] for s in raw if s])
        if not scripts:
            raise LLMUnavailable("AI 扩写调用失败或未返回有效文案；请检查 LLM 配置，或改用「模板组合」引擎")
        scripts, rule_issues = _apply_dialog_rules(scripts)
        return {
            "scripts": scripts,
            "source": "llm_expand",
            "ai_generated": True,
            "count": len(scripts),
            "rule_issues": rule_issues,
            "notice": "文案由 LLM 真实扩写，已按运营配置的对话规则做长度/CTA/表述检查，请核对业务事实后再排产。",
        }

    scripts = generate_template_scripts(
        count=count,
        business=payload.get("business", ""),
        audience=payload.get("audience", ""),
        selling_points=payload.get("selling_points"),
        cta=payload.get("cta", ""),
        skill_id=skill_id,
        exclude=payload.get("exclude"),
    )
    scripts, rule_issues = _apply_dialog_rules(scripts)
    return {
        "scripts": scripts,
        "rule_issues": rule_issues,
        "source": "template_combo",
        "ai_generated": False,
        "count": len(scripts),
        "notice": "按获客/口播话术骨架组合生成，非 AI 生成；已按运营配置的对话规则校正长度与结尾号召，请核对真实业务信息，避免绝对化与功效承诺。",
    }


_NUMBER_PREFIX = re.compile(r"^\s*(?:\d+[\.、\)）]|[一二三四五六七八九十]+[、\.]|[-\*•])\s*")


def parse_imported_scripts(raw: str) -> dict:
    """支持纯文本（每行一条）与 CSV（自动识别表头/文案列），去重并给出跳过原因"""
    text = (raw or "").replace("\ufeff", "").strip()
    candidates: list[str] = []

    if not text:
        return {"texts": [], "skipped": [], "total": 0, "unique": 0}

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    looks_csv = "," in lines[0] or "\t" in lines[0]
    if looks_csv:
        try:
            delimiter = "\t" if "\t" in lines[0] else ","
            rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
            hdr = [c.strip().lower() for c in rows[0]]
            script_cols = [i for i, c in enumerate(hdr) if c in ("文案", "口播文案", "脚本", "text", "script", "content")]
            if script_cols:
                candidates = [r[script_cols[0]].strip() for r in rows[1:] if r and script_cols[0] < len(r)]
            else:
                # 无表头：取每行第一列，或整行合并
                candidates = [",".join(c).strip() for c in rows if c]
        except csv.Error:
            candidates = lines
    else:
        candidates = lines

    skipped = []
    cleaned = []
    for idx, value in enumerate(candidates, start=1):
        cleaned_value = _NUMBER_PREFIX.sub("", str(value)).strip()
        if not cleaned_value:
            skipped.append({"line": idx, "reason": "空行", "preview": ""})
        elif len(cleaned_value) > MAX_SCRIPT_LENGTH:
            skipped.append({"line": idx, "reason": f"超过 {MAX_SCRIPT_LENGTH} 字", "preview": cleaned_value[:40]})
        else:
            cleaned.append(cleaned_value)

    unique = _dedupe(cleaned)
    dup_count = len(cleaned) - len(unique)
    if dup_count:
        skipped.append({"line": 0, "reason": f"自动去重 {dup_count} 条", "preview": ""})
    return {
        "texts": unique[:MAX_SCRIPTS],
        "skipped": skipped,
        "total": len(candidates),
        "unique": len(unique),
    }


def _apply_dialog_rules(scripts: list[str]) -> tuple[list[str], list[str]]:
    """
    对生成的文案套用运营配置的「对话规则」：超长截断、缺 CTA 补齐、表述规范词提示。
    只做业务话术规范化，不做内容安全判定（那个必须走专业审核服务）。
    """
    out: list[str] = []
    issues: list[str] = []
    for idx, text in enumerate(scripts):
        result = dialog_rules.apply_to_script(text)
        out.append(result["text"])
        for issue in result["issues"]:
            issues.append(f"第{idx + 1}条：{issue}")
    return out, issues
