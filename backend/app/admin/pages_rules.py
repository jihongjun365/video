"""
运营管理端 · 规则页：对话 / 积分 / 成本定价

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
from urllib.parse import quote

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    creation_modes,
    credit_rules,
    dialog_rules,
    pricing,
)
from ..styles import list_styles
from .core import (
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
)


@admin_app.get("/dialog", response_class=HTMLResponse)
def dialog_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    rules = dialog_rules.get_rules()
    tone_opts = "".join(
        f"<option value='{k}' {'selected' if rules['tone'] == k else ''}>{k} — {e(v)}</option>"
        for k, v in dialog_rules.TONE_PRESETS.items()
    )
    platform_opts = "".join(
        f"<option value='{k}' {'selected' if rules['platform'] == k else ''}>{k} — {e(v)}</option>"
        for k, v in dialog_rules.PLATFORM_PRESETS.items()
    )
    preview = dialog_rules.apply_to_script("这是一条示例文案，用来演示规则会怎么处理生成的文案")
    prompt_preview = dialog_rules.build_prompt_suffix()
    saved_note = '<div class="ok">已保存，下一次生成文案立即生效</div>' if saved else ""

    body = f"""
<h1>对话规则</h1>
<div class="sub">约束 AI 生成口播文案时遵守的话术规范（语气/平台/长度/CTA/表述规范）</div>
{saved_note}
<div class="card" style="margin-bottom:18px">
<form method="post" action="/admin/dialog">
<div class="row">
  <label class="note">口播语气<select name="tone" style="max-width:420px">{tone_opts}</select></label>
</div>
<div class="row">
  <label class="note">投放平台<select name="platform" style="max-width:480px">{platform_opts}</select></label>
</div>
<div class="row">
  <label class="note">单条字数上限 <input type="number" name="max_chars" value="{e(rules['max_chars'])}" min="20" max="600"></label>
  <label class="note">结尾行动号召 <input type="text" name="cta" value="{e(rules['cta'])}" placeholder="如：点击下方链接领取" style="width:220px"></label>
</div>
<div class="row">
  <label class="note" style="flex:1">表述规范词（逗号分隔，命中只提示不自动删）
  <input type="text" name="banned_phrases" value="{e(','.join(rules['banned_phrases']))}" placeholder="如：最便宜,绝对第一" style="width:100%"></label>
</div>
<div class="row">
  <label class="note" style="flex:1">附加要求（原样拼进 prompt）
  <input type="text" name="extra_instructions" value="{e(rules['extra_instructions'])}" placeholder="如：必须提到免费试用7天" style="width:100%"></label>
</div>
<button class="primary" type="submit">保存对话规则</button>
</form>
</div>

<h2>会拼进 AI 提示词的内容</h2>
<pre class="card note" style="white-space:pre-wrap">{e(prompt_preview)}</pre>

<h2>规则处理示例</h2>
<div class="card note">
输入：{e('这是一条示例文案，用来演示规则会怎么处理生成的文案')}<br>
输出：{e(preview['text'])}<br>
提示：{e('；'.join(preview['issues']) if preview['issues'] else '无（符合规则）')}
</div>

<div class="note" style="margin-top:14px">
<b>边界说明</b>：这里配置的是<b>业务话术规范</b>，不是内容安全审核。
"表述规范词"用于规避广告法极限词、竞品名等业务风险；政治/色情/违法违规等内容仍必须由
专业审核服务（阿里云内容安全 / 腾讯云天御）判定，系统不会用这份词表冒充审核结果。
</div>
"""
    return _page("对话规则", body, admin, "dialog")


@admin_app.post("/dialog")
def save_dialog_rules(
    request: Request,
    tone: str = Form("professional"),
    platform: str = Form("generic"),
    max_chars: int = Form(100),
    cta: str = Form(""),
    banned_phrases: str = Form(""),
    extra_instructions: str = Form(""),
):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    saved = dialog_rules.save_rules(
        tone=tone, platform=platform, max_chars=max_chars, cta=cta,
        banned_phrases=banned_phrases, extra_instructions=extra_instructions,
    )
    _audit(admin, "save_dialog_rules", "dialog.*",
           f"tone={saved['tone']} platform={saved['platform']} max_chars={saved['max_chars']}")
    return _redirect("/admin/dialog?saved=1")


@admin_app.get("/credits", response_class=HTMLResponse)
def credits_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    rules = credit_rules.get_rules()
    styles = list_styles()
    try:
        modes = creation_modes.list_modes()
    except Exception:  # 注册表异常不该拖垮整个页面
        modes = []

    style_rows = "".join(
        f"<tr><td>{e(st['name'])}</td><td class='mono'>{e(st['style_id'])}</td>"
        f"<td>{e(credit_rules.cost_for(st['style_id'], None))}</td>"
        f"<td><form class='inline' method='post' action='/admin/credits/style'>"
        f"<input type='hidden' name='style_id' value='{e(st['style_id'])}'>"
        f"<input type='number' name='cost' min='0' max='1000' "
        f"value='{e(rules['by_style'].get(st['style_id'], rules['default']))}'>"
        f"<button class='primary small' type='submit'>保存</button></form>"
        f"{'<form method=post action=/admin/credits/style/clear><input type=hidden name=style_id value=' + e(st['style_id']) + '><button class=ghost small type=submit>恢复默认</button></form>' if st['style_id'] in rules['by_style'] else ''}"
        f"</td></tr>"
        for st in styles
    )
    mode_rows = "".join(
        f"<tr><td>{e(m.get('name') or m.get('mode_id'))}</td><td class='mono'>{e(m.get('mode_id'))}</td>"
        f"<td>{e(credit_rules.cost_for(None, m.get('mode_id')))}</td>"
        f"<td><form class='inline' method='post' action='/admin/credits/mode'>"
        f"<input type='hidden' name='mode_id' value='{e(m.get('mode_id'))}'>"
        f"<input type='number' name='cost' min='0' max='1000' "
        f"value='{e(rules['by_mode'].get(m.get('mode_id'), rules['default']))}'>"
        f"<button class='primary small' type='submit'>保存</button></form>"
        f"{'<form method=post action=/admin/credits/mode/clear><input type=hidden name=mode_id value=' + e(m.get('mode_id')) + '><button class=ghost small type=submit>恢复默认</button></form>' if m.get('mode_id') in rules['by_mode'] else ''}"
        f"</td></tr>"
        for m in modes
    ) or "<tr><td colspan='4' class='note'>没有可配置的创作模式</td></tr>"

    saved_note = '<div class="ok">已保存，立即生效（无需重启服务）</div>' if saved else ""
    body = f"""
<h1>积分规则</h1>
<div class="sub">决定每条视频扣多少积分：<b>创作模式单价 &gt; 风格单价 &gt; 全局默认</b></div>
{saved_note}

<div class="card" style="margin-bottom:18px">
<form class="inline" method="post" action="/admin/credits/default">
<span class="note" style="margin-right:6px">全局默认单价（积分/条）</span>
<input type="number" name="cost" min="0" max="1000" value="{e(rules['default'])}">
<button class="primary" type="submit">保存默认价</button></form>
<div class="note" style="margin-top:10px">填 0 表示该风格/模式免费；批量生成按「条数 × 单价」一次性扣减；规则存在 app_settings 表。</div>
</div>

<h2>按风格定价</h2>
<table><thead><tr><th>风格</th><th>style_id</th><th>当前单价</th><th>修改</th></tr></thead>
<tbody>{style_rows}</tbody></table>

<h2>按创作模式定价</h2>
<table><thead><tr><th>模式</th><th>mode_id</th><th>当前单价</th><th>修改</th></tr></thead>
<tbody>{mode_rows}</tbody></table>

<h2>生效示例</h2>
<div class="card note">
用户当前余额 10 积分，选择「{e(styles[0]['name'] if styles else '卡片口播风')}」生成 1 条 →
扣 {e(credit_rules.cost_for(styles[0]['style_id'] if styles else 'card_host', None))} 积分；
批量提交 10 条则扣 {e(credit_rules.cost_for(styles[0]['style_id'] if styles else 'card_host', None) * 10)} 积分。
积分不足时接口返回 402 并说明需要多少。
</div>
"""
    return _page("积分规则", body, admin, "credits")


@admin_app.post("/credits/default")
def save_default_cost(request: Request, cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_default(cost)
    _audit(admin, "set_credit_default", "credit.default", str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/style")
def save_style_cost(request: Request, style_id: str = Form(""), cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_style_cost(style_id, cost)
    _audit(admin, "set_credit_style", style_id, str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/style/clear")
def clear_style_cost(request: Request, style_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    credit_rules.clear_style_cost(style_id)
    _audit(admin, "clear_credit_style", style_id)
    return _redirect("/admin/credits?saved=1")


_PRICE_LABELS = {
    "machine_hour_yuan": "机时（元/小时）",
    "tts_1k_chars_yuan": "配音（元/千字）",
    "storage_gb_month_yuan": "存储（元/GB·月）",
    "traffic_gb_yuan": "出网（元/GB）",
    "storage_months": "存储折算月数",
    "multiplier": "售价倍率（成本 × N）",
    "yuan_per_credit": "1 积分 = 多少元",
    "min_credits": "单条最低积分",
    "max_credits": "单条最高积分",
    "estimate_chars_per_second": "估算：口播语速（字/秒）",
    "estimate_render_ratio": "估算：文案机时 ÷ 成片时长",
    "estimate_edit_ratio": "估算：剪辑机时 ÷ 源片时长",
    "estimate_overhead_seconds": "估算：每次固定开销（秒）",
}


@admin_app.get("/pricing", response_class=HTMLResponse)
def pricing_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    desc = pricing.describe()
    prices = desc["prices"]
    mode = desc["mode"]
    observed = pricing.observed()
    rows = "".join(
        f"<tr><td>{e(_PRICE_LABELS.get(key, key))}</td>"
        f"<td class='mono'>{e(key)}</td>"
        f"<td>{e(prices[key])}</td>"
        f"<td><input form='price-form' type='number' step='0.01' min='0' name='{e(key)}' value='{e(prices[key])}'></td></tr>"
        for key in _PRICE_LABELS
    )
    examples = pricing.examples()
    example_rows = "".join(
        f"<tr><td>{e(row['label'])}</td>"
        f"<td>{e(row['estimate_credits'])} 积分</td>"
        f"<td>{e(round(row['estimate_cost_yuan'], 3))} 元 → 售 {e(round(row['estimate_price_yuan'], 2))} 元</td>"
        f"<td>{e(row['fixed_credits'])} 积分</td></tr>"
        for row in examples
    )
    kind_rows = "".join(
        f"<tr><td>{e(kind)}</td><td>{e(stat['count'])}</td>"
        f"<td>{e(stat.get('avg_cost_yuan', 0))} 元</td>"
        f"<td>{e(stat.get('avg_credits', 0))}</td>"
        f"<td>{e(stat.get('avg_machine_seconds', 0))} 秒</td>"
        f"<td>{e(stat['refunded'])} / {e(stat['surcharged'])}</td></tr>"
        for kind, stat in (observed["by_kind"] or {}).items()
    ) or "<tr><td colspan='6' class='note'>还没有已结算的任务</td></tr>"

    mode_note = (
        "<div class='ok'>当前：按实测成本动态定价（提交时预扣，跑完多退少补）</div>"
        if mode == "dynamic" else
        "<div class='err'>当前：固定单价（按「积分规则」页里配置的单价扣费，与改造前一致）</div>"
    )
    saved_note = '<div class="ok">已保存，立即生效（无需重启服务）</div>' if saved else ""
    body = f"""
<h1>成本定价</h1>
<div class="sub">售价 = 实测成本 × 倍率；1 积分 = ¥{e(prices['yuan_per_credit'])}；积分向上取整并夹在
[{e(prices['min_credits'])}, {e(prices['max_credits'])}] 之间</div>
{saved_note}{mode_note}

<div class="card" style="margin-bottom:18px">
<div class="note" style="margin-bottom:10px">计费口径：{' '.join(e(v) for v in desc['items'].values())}</div>
<div class="row">
<form class="inline" method="post" action="/admin/pricing/mode">
<select name="mode">
<option value="dynamic" {'selected' if mode == 'dynamic' else ''}>按实测成本动态定价（推荐）</option>
<option value="credit" {'selected' if mode == 'credit' else ''}>固定单价（回滚用，等同改造前）</option>
</select><button class="primary" type="submit">切换计费模式</button></form>
</div>
<div class="note">{e(desc['note'])}</div>
</div>

<h2>单价与口径</h2>
<form id="price-form" method="post" action="/admin/pricing/save">
<table><thead><tr><th>项目</th><th>配置键</th><th>当前值</th><th>修改</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="row" style="margin-top:12px"><button class="primary" type="submit">保存全部单价</button>
<a class="note" href="/admin/pricing">放弃修改</a></div>
</form>

<h2>改价前后对比（估算值）</h2>
<table><thead><tr><th>典型任务</th><th>动态定价（估算）</th><th>其中成本</th><th>原固定单价</th></tr></thead>
<tbody>{example_rows}</tbody></table>
<div class="note">固定单价取自「积分规则」页的默认单价；动态定价是按字数/片长的估算，实际以结算为准。</div>

<h2>实测对账（最近 {e(observed['settled_tasks'])} 条已结算任务）</h2>
<table><thead><tr><th>类型</th><th>任务数</th><th>平均成本</th><th>平均积分</th><th>平均机时</th><th>退 / 补（积分）</th></tr></thead>
<tbody>{kind_rows}</tbody></table>
<div class="note">实测机时 ÷ 成片时长 = {e(observed['observed_render_ratio'] if observed['observed_render_ratio'] is not None else '—')}
（当前估算配置 {e(observed['configured_render_ratio'])}）——差得远就说明估算要重新校准。</div>
"""
    return _page("成本定价", body, admin, "pricing")


@admin_app.post("/pricing/mode")
def save_pricing_mode(request: Request, mode: str = Form("dynamic")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    try:
        value = pricing.set_mode(mode)
    except ValueError as e:
        return _redirect(f"/admin/pricing?error={quote(str(e))}")
    _audit(admin, "set_pricing_mode", pricing.SETTING_MODE, value)
    return _redirect("/admin/pricing?saved=1")


@admin_app.post("/pricing/save")
async def save_prices(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    form = await request.form()
    changed = []
    for key in _PRICE_LABELS:
        if key not in form:
            continue
        raw = str(form.get(key) or "").strip()
        if raw == "":
            continue
        try:
            value = pricing.set_price(key, raw)
        except ValueError as e:
            return _redirect(f"/admin/pricing?error={quote(str(e))}")
        changed.append(f"{key}={value}")
    _audit(admin, "set_prices", "price.*", ", ".join(changed) or "no change")
    return _redirect("/admin/pricing?saved=1")


@admin_app.post("/credits/mode")
def save_mode_cost(request: Request, mode_id: str = Form(""), cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_mode_cost(mode_id, cost)
    _audit(admin, "set_credit_mode", mode_id, str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/mode/clear")
def clear_mode_cost(request: Request, mode_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    credit_rules.clear_mode_cost(mode_id)
    _audit(admin, "clear_credit_mode", mode_id)
    return _redirect("/admin/credits?saved=1")
