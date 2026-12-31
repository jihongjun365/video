"""
积分定价 —— 按真实成本动态定价。

【为什么要有这个模块】
以前的规则是「运营在管理端填一个固定单价」（`credit_rules.py`）：30 秒的口播和 5 分钟的知识
图解扣一样多积分，可成本差了十几倍 —— 长视频是亏的，短视频是多收的。这个模块把扣费改成
「先算这次真实花了多少钱，再按倍率换成积分」。

【定价口径】（2026-12-31 由产品负责人确认，可在管理端改，不用改代码）
    机时      ¥0.8   / 小时   渲染、剪辑、合成都吃这台机器的 CPU
    配音      ¥2.0   / 千字   按真正送进 TTS 的字数（静音回退时不算钱）
    存储      ¥0.12  / GB·月  成片与源片，按 `storage_months` 个月保留期折算一次
    出网      ¥0.5   / GB     用户下载成片（按成片体积估）
    售价 = 成本 × 5
    1 积分 = ¥1.00
    积分 = ceil(售价 ÷ 积分汇率)，夹在 [min_credits, max_credits] 之间（默认 1 ~ 200）

【两个阶段：预扣 + 结算】
动态定价最难的不是算式，是**提交时还不知道真实耗时**。
- 预扣（提交时）：用 `estimate_credits()` 按字数 / 源片时长估算，先扣；
- 结算（跑完）：用 `settle_credits()` 按实测用量算真实价格，**多扣的退回、少扣的补扣**，
  补扣不会把余额扣成负数（余额不够就扣到 0 并在账单里注明差额）；
- 失败任务仍然全额退预扣（与动态定价无关，行为不变）。

【如实说明】
- 机时按任务**墙钟时间**折算。单机串行时约等于 CPU 占用；同一台机器上并发跑多个任务时
  会低估真实成本（CPU 争抢更贵），这时应该按 worker 副本数调整机时单价。
- 存储只按保留期折算一次，不是真按月扣费；`HISTORY_RETENTION_DAYS` / 源片过期策略变了要同步 `storage_months`。
- 估算是估算：短视频上估算误差影响不大（1~2 积分），长视频上会明显，所以结算差额必须真的退/补，
  不能只在文档里写「大致准」。
- 单元价格是产品负责人给的数字，不是我从云厂商报价单核出来的；换供应商要自己复核。
"""
import math

from . import db

SETTING_MODE = "pricing.mode"
PRICE_PREFIX = "price."

#: 单价与口径的默认值（管理端未配置时用这一套）
DEFAULTS = {
    "pricing.mode": "dynamic",              # dynamic | credit（credit = 旧的固定单价规则，回滚开关）
    "price.machine_hour_yuan": 0.8,         # 机时：元 / 小时
    "price.tts_1k_chars_yuan": 2.0,         # 配音：元 / 千字
    "price.storage_gb_month_yuan": 0.12,    # 存储：元 / GB·月
    "price.traffic_gb_yuan": 0.5,           # 出网：元 / GB
    "price.storage_months": 1.0,            # 按几个月保留期折算存储
    "price.multiplier": 5.0,                # 售价 = 成本 × 倍率
    "price.yuan_per_credit": 1.0,           # 1 积分值多少人民币
    "price.min_credits": 1,                 # 单条最低积分（防止 0 元单）
    "price.max_credits": 200,               # 单条最高积分（防止估错把用户扣穿）
    # 估算用：提交时还不知道真实耗时，靠这两个比例把「时长」换算成「机时」
    "price.estimate_chars_per_second": 4.5,      # 中文口播语速，约 4.5 字/秒
    "price.estimate_render_ratio": 1.6,          # 文案渲染：机时 ÷ 成片时长（沙盒实测，见 docs）
    "price.estimate_edit_ratio": 0.6,            # 口播剪辑：机时 ÷ 源片时长（沙盒实测，见 docs）
    "price.estimate_overhead_seconds": 3.0,      # 每次任务固定开销（读写文件、起进程、质检）
}

MAX_MULTIPLIER = 100.0
MAX_UNIT_PRICE = 1000.0


def _num(raw, default: float) -> float:
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return float(default)


def get_prices() -> dict:
    """读单价（app_settings 覆盖默认值）。非法值一律回退默认，避免运营手滑把价格写成负数。"""
    settings = db.get_settings(PRICE_PREFIX)
    prices = {}
    for key, default in DEFAULTS.items():
        if not key.startswith(PRICE_PREFIX):
            continue
        value = _num(settings.get(key, default), default)
        if value < 0:
            value = float(default)
        if key == "price.multiplier":
            value = min(value, MAX_MULTIPLIER)
        elif key.endswith("_yuan"):
            value = min(value, MAX_UNIT_PRICE)
        prices[key[len(PRICE_PREFIX):]] = value
    return prices


def get_mode() -> str:
    """dynamic（按实测成本）或 credit（旧的固定单价，回滚用）"""
    raw = str(db.get_settings("pricing.").get(SETTING_MODE, DEFAULTS[SETTING_MODE])).strip().lower()
    return raw if raw in ("dynamic", "credit") else DEFAULTS[SETTING_MODE]


def set_mode(mode: str) -> str:
    value = str(mode).strip().lower()
    if value not in ("dynamic", "credit"):
        raise ValueError("计费模式只能是 dynamic 或 credit")
    db.set_setting(SETTING_MODE, value)
    return value


def set_price(key: str, value) -> float:
    """改单价。key 可以带 `price.` 前缀也可以不带；返回夹取后的值。"""
    name = key[len(PRICE_PREFIX):] if key.startswith(PRICE_PREFIX) else key
    full = f"{PRICE_PREFIX}{name}"
    if full not in DEFAULTS:
        raise ValueError(f"未知的价格项：{key}")
    parsed = _num(value, -1)
    if parsed < 0:
        raise ValueError("单价不能是负数")
    if full == "price.multiplier":
        parsed = min(parsed, MAX_MULTIPLIER)
    elif full.endswith("_yuan"):
        parsed = min(parsed, MAX_UNIT_PRICE)
    db.set_setting(full, str(parsed))
    return parsed


# ---------------- 成本 → 积分 ----------------

def cost_breakdown(usage: dict, prices: dict | None = None) -> dict:
    """把实测用量换算成人民币成本（分项列出，方便对账时一眼看出贵在哪）"""
    p = prices or get_prices()
    machine_seconds = max(0.0, _num(usage.get("machine_seconds"), 0))
    tts_chars = max(0, int(_num(usage.get("tts_chars"), 0)))
    output_gb = max(0.0, _num(usage.get("output_bytes"), 0)) / 1e9
    source_gb = max(0.0, _num(usage.get("source_bytes"), 0)) / 1e9
    stored_gb = output_gb + source_gb
    months = max(0.0, p["storage_months"])

    machine_yuan = machine_seconds / 3600.0 * p["machine_hour_yuan"]
    tts_yuan = tts_chars / 1000.0 * p["tts_1k_chars_yuan"]
    storage_yuan = stored_gb * p["storage_gb_month_yuan"] * months
    traffic_yuan = output_gb * p["traffic_gb_yuan"]
    total = machine_yuan + tts_yuan + storage_yuan + traffic_yuan
    return {
        "machine_seconds": round(machine_seconds, 2),
        "tts_chars": tts_chars,
        "output_bytes": int(_num(usage.get("output_bytes"), 0)),
        "source_bytes": int(_num(usage.get("source_bytes"), 0)),
        "machine_yuan": round(machine_yuan, 4),
        "tts_yuan": round(tts_yuan, 4),
        "storage_yuan": round(storage_yuan, 4),
        "traffic_yuan": round(traffic_yuan, 4),
        "cost_yuan": round(total, 4),
    }


def credits_for_cost(cost_yuan: float, prices: dict | None = None) -> dict:
    """成本 → 售价 → 积分（向上取整并夹取上下限）"""
    p = prices or get_prices()
    price_yuan = max(0.0, cost_yuan) * p["multiplier"]
    rate = p["yuan_per_credit"] if p["yuan_per_credit"] > 0 else 1.0
    raw = price_yuan / rate
    credits = math.ceil(raw - 1e-9)      # 1e-9 抵消浮点误差，避免 3.0000000001 被算成 4
    credits = max(int(p["min_credits"]), credits)
    credits = min(int(p["max_credits"]), credits)
    return {"price_yuan": round(price_yuan, 4), "credits": credits, "raw_credits": round(raw, 3)}


def quote(usage: dict, prices: dict | None = None) -> dict:
    """完整报价：分项成本 + 售价 + 积分（结算和估算共用同一个算式）"""
    p = prices or get_prices()
    cost = cost_breakdown(usage, p)
    priced = credits_for_cost(cost["cost_yuan"], p)
    return {
        "usage": cost,
        "cost_yuan": cost["cost_yuan"],
        "price_yuan": priced["price_yuan"],
        "credits": priced["credits"],
        "raw_credits": priced["raw_credits"],
        "prices": {k: p[k] for k in ("multiplier", "yuan_per_credit", "min_credits", "max_credits")},
    }


# ---------------- 提交时估算 ----------------

def estimate_usage(kind: str, text: str = "", duration_ms: int = 0, source_bytes: int = 0) -> dict:
    """
    提交时还没有真实用量，用数量级的估算先扣费。

    - kind="text"：按字数估时长（4.5 字/秒），再乘渲染比例估机时；成片体积按 8MB/分钟估；
    - kind="talking_head"：源片时长已知，按剪辑比例估机时；成片体积按源片体积估。
    """
    p = get_prices()
    chars = len((text or "").replace(" ", "").replace("\n", ""))
    if kind == "text":
        seconds = chars / max(0.1, p["estimate_chars_per_second"])
        machine_seconds = seconds * p["estimate_render_ratio"] + p["estimate_overhead_seconds"]
        output_bytes = int(seconds * 8 * 1024 * 1024 / 60)   # 8MB/分钟（1080p 口播量级）
        tts_chars = chars
        source_bytes = 0
    else:
        seconds = max(0.0, duration_ms / 1000.0)
        machine_seconds = seconds * p["estimate_edit_ratio"] + p["estimate_overhead_seconds"]
        output_bytes = int(source_bytes * 0.8)
        tts_chars = 0
    return {
        "kind": kind,
        "estimated": True,
        "machine_seconds": round(machine_seconds, 2),
        "tts_chars": tts_chars,
        "output_bytes": output_bytes,
        "source_bytes": source_bytes,
        "duration_s": round(seconds, 2),
    }


def estimate_credits(kind: str, text: str = "", duration_ms: int = 0, source_bytes: int = 0) -> dict:
    prices = get_prices()
    usage = estimate_usage(kind, text=text, duration_ms=duration_ms, source_bytes=source_bytes)
    result = quote(usage, prices)
    result["usage"]["estimated"] = True
    return result


def credits_for_submit(
    kind: str, fixed_credits: int, text: str = "", duration_ms: int = 0, source_bytes: int = 0,
) -> tuple[int, dict | None]:
    """
    提交时的预扣积分：动态模式走估算，固定单价模式原样返回旧规则的单价。

    返回 (积分, 估算明细或 None)。明细给接口响应/前端展示用，说明「为什么这次扣这么多」。
    """
    if get_mode() != "dynamic":
        return int(fixed_credits), None
    estimate = estimate_credits(kind, text=text, duration_ms=duration_ms, source_bytes=source_bytes)
    estimate["fixed_credits"] = int(fixed_credits)
    return estimate["credits"], estimate


# ---------------- 结算：多退少补 ----------------

def settle_task(task_id: str, user_id: str | None, charged_credits: int, usage: dict) -> dict:
    """
    用实测用量结算一次任务，并把差额退回/补扣。

    返回的 dict 会写进 task_states.usage，也是给用户看的账单：
    `{"charged": 3, "credits": 2, "refunded": 1, "cost_yuan": 0.41, ...}`。

    幂等：同一个任务已经有结算记录时直接返回旧记录，不会重复退钱
    （worker 重试、管理端重跑都可能触发同一条任务跑两次）。
    """
    existing = _existing_settlement(task_id)
    if existing:
        return existing

    prices = get_prices()
    result = quote(usage, prices)
    actual = result["credits"]
    charged = max(0, int(charged_credits))
    refunded = 0
    surcharged = 0
    unpaid = 0
    if user_id:
        diff = actual - charged
        if diff <= 0:
            refunded = -diff
            db.refund_credit(user_id, refunded)
        elif db.deduct_credit(user_id, diff):
            surcharged = diff
        else:
            # 补扣不能把余额扣成负数：能扣多少扣多少，差额如实记在账单里让运营看见
            snapshot = db.get_user_by_id(user_id) or {}
            take = min(diff, max(0, int(snapshot.get("credits") or 0)))
            if take and db.deduct_credit(user_id, take):
                surcharged = take
            unpaid = diff - surcharged

    settlement = {
        "mode": get_mode(),
        "charged": charged,
        "credits": actual,
        "refunded": refunded,
        "surcharged": surcharged,
        "usage": result["usage"],
        "cost_yuan": result["cost_yuan"],
        "price_yuan": result["price_yuan"],
        "prices": result["prices"],
        "settled_at": db_now(),
    }
    if unpaid:
        settlement["surcharge_unpaid"] = unpaid
        settlement["note"] = "余额不足，差额未补扣（运营可在账单里看到）"
    _save_settlement(task_id, settlement)
    return settlement


def db_now() -> float:
    import time
    return round(time.time(), 3)


def _existing_settlement(task_id: str) -> dict | None:
    state = db.get_task_state(task_id) or {}
    usage = state.get("usage") or {}
    settled = usage.get("settlement")
    return settled if isinstance(settled, dict) else None


def _save_settlement(task_id: str, settlement: dict) -> None:
    state = db.get_task_state(task_id) or {}
    usage = dict(state.get("usage") or {})
    usage["settlement"] = settlement
    db.update_task_state(task_id, usage=usage)


# ---------------- 给管理端/前端看的说明 ----------------

def describe() -> dict:
    """当前生效的定价口径（管理端展示 + 前端「预计扣多少」的解释）"""
    prices = get_prices()
    mode = get_mode()
    return {
        "mode": mode,
        "enabled": mode == "dynamic",
        "prices": prices,
        "formula": "积分 = ceil(实测成本 × 倍率 ÷ 每积分汇率)，夹在 [min, max]",
        "items": {
            "machine": f"机时 ¥{prices['machine_hour_yuan']:.2f}/小时",
            "tts": f"配音 ¥{prices['tts_1k_chars_yuan']:.2f}/千字",
            "storage": f"存储 ¥{prices['storage_gb_month_yuan']:.2f}/GB·月 × {prices['storage_months']:g} 月",
            "traffic": f"出网 ¥{prices['traffic_gb_yuan']:.2f}/GB",
            "multiplier": f"售价 = 成本 × {prices['multiplier']:g}",
            "rate": f"1 积分 = ¥{prices['yuan_per_credit']:.2f}",
        },
        "note": (
            "提交时先按估算预扣，跑完按实测用量多退少补；失败任务全额退回预扣。"
            "机时按任务墙钟时间折算，同机并发多个任务时会低估。"
        ),
    }


def observed(limit: int = 500) -> dict:
    """
    最近任务的实际成本对账（管理端用）。

    两件事：
    1. 真实成本 vs 收了多少积分 —— 直接回答"动态定价到底有没有赚"；
    2. 实测机时 ÷ 成片时长 —— 用来校准 `estimate_render_ratio`，估算偏差大就改这个比例。
    """
    rows = db.recent_usage(limit)
    settled = [r for r in rows if isinstance(r.get("settlement"), dict)]
    kind_stats: dict[str, dict] = {}
    for row in settled:
        kind = row.get("kind") or "unknown"
        stat = kind_stats.setdefault(kind, {"count": 0, "cost_yuan": 0.0, "credits": 0, "machine_seconds": 0.0,
                                            "refunded": 0, "surcharged": 0})
        settlement = row["settlement"]
        stat["count"] += 1
        stat["cost_yuan"] += _num(settlement.get("cost_yuan"), 0)
        stat["credits"] += int(_num(settlement.get("credits"), 0))
        stat["machine_seconds"] += _num(row.get("machine_seconds"), 0)
        stat["refunded"] += int(_num(settlement.get("refunded"), 0))
        stat["surcharged"] += int(_num(settlement.get("surcharged"), 0))
    for stat in kind_stats.values():
        if stat["count"]:
            stat["avg_cost_yuan"] = round(stat["cost_yuan"] / stat["count"], 4)
            stat["avg_credits"] = round(stat["credits"] / stat["count"], 2)
            stat["avg_machine_seconds"] = round(stat["machine_seconds"] / stat["count"], 1)
        stat["cost_yuan"] = round(stat["cost_yuan"], 4)

    # 只统计「真实配音成功」的样本：TTS 失败重试会白等几十秒，把墙钟机时抬高十几倍，
    # 拿这种样本去校准渲染比例只会把估算带偏（沙盒里就出现过 7.5 倍 vs 配置 1.6 的假信号）。
    ratios = []
    for row in settled:
        duration_ms = _num(row.get("output_duration_ms"), 0)
        if duration_ms > 1000 and row.get("kind") == "text" and _num(row.get("tts_chars"), 0) > 0:
            ratios.append(_num(row.get("machine_seconds"), 0) / (duration_ms / 1000.0))
    ratios.sort()
    return {
        "settled_tasks": len(settled),
        "by_kind": kind_stats,
        "ratio_samples": len(ratios),
        "observed_render_ratio": round(ratios[len(ratios) // 2], 2) if ratios else None,
        "configured_render_ratio": get_prices()["estimate_render_ratio"],
        "note": (
            "observed_render_ratio 只用「真实配音成功」的样本算中位数（失败重试会把墙钟机时抬高十几倍，"
            "那是假信号）；样本不足时显示 —，与配置值差得远再改估算比例。"
        ),
    }


def examples() -> list[dict]:
    """管理端「改价前后的差别」示例表：固定单价 vs 动态定价"""
    from . import credit_rules

    samples = [
        ("30 秒口播 · 130 字", "text", "一二三四五六七八九十" * 13, 0),
        ("60 秒口播 · 260 字", "text", "一二三四五六七八九十" * 26, 0),
        ("3 分钟真人口播（源片）", "talking_head", "", 180_000),
    ]
    rows = []
    for label, kind, text, duration_ms in samples:
        est = estimate_credits(kind, text=text, duration_ms=duration_ms, source_bytes=30_000_000)
        fixed = credit_rules.cost_for("talking_head" if kind == "talking_head" else None, None)
        rows.append({
            "label": label,
            "kind": kind,
            "estimate_credits": est["credits"],
            "estimate_cost_yuan": est["cost_yuan"],
            "estimate_price_yuan": est["price_yuan"],
            "fixed_credits": fixed,
            "detail": est["usage"],
        })
    return rows
