"""
套餐 / 订单 / 支付回调 / 兑换码 / 用量

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
from fastapi import APIRouter, Depends, HTTPException, Request

from .. import (
    alipay_service,
    config,
    db,
    payment,
    pricing,
    redeem_rules,
    security,
)
from ..deps import get_current_user
from ..schemas import (
    CreateOrderRequest,
    CreateOrderResponse,
    PriceQuoteRequest,
    PriceQuoteResponse,
    RedeemRequest,
    RedeemResponse,
    UserUsageStats,
)

router = APIRouter()


@router.post("/api/pricing/quote", response_model=PriceQuoteResponse)
def price_quote(req: PriceQuoteRequest, current_user: dict = Depends(get_current_user)):
    """
    下单前试算：这条大概扣多少积分。

    为什么要这个接口：改成按实测成本定价后，扣费不再是一个固定数字，
    用户点"生成"之前就该看到大概要花多少，而不是提交后才知道。
    **只回积分**，不回单价和成本明细 —— 那些是运营数据（毛利），不能给到用户端。
    """
    if pricing.get_mode() != "dynamic":
        from .. import credit_rules
        fixed = credit_rules.cost_for("talking_head" if req.kind == "talking_head" else None, None)
        return PriceQuoteResponse(
            credits=fixed, credits_estimated=False, mode="credit",
            note="当前为固定单价计费，提交即按此积分扣费。",
        )
    quote = pricing.estimate_credits(req.kind, text=req.text, duration_ms=req.duration_ms)
    return PriceQuoteResponse(
        credits=quote["credits"],
        credits_estimated=True,
        mode="dynamic",
        note="按本次篇幅/片长估算，跑完按实测用量多退少补；失败全额退回。",
    )


@router.post("/api/redeem", response_model=RedeemResponse)
def redeem(req: RedeemRequest, request: Request, current_user: dict = Depends(get_current_user)):
    """
    核销兑换码。规则（每人上限/有效期/使用次数）全部在 db.redeem_code 里强制校验，
    任一不满足直接 400 并给出可读原因，不会出现"扣了一半"的中间状态。
    """
    code = (req.code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="请输入兑换码")

    limit_key = security.client_key(request, "redeem")
    retry_after = security.redeem_limiter.retry_after(limit_key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=f"尝试次数过多，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        result = db.redeem_code(code, current_user["id"])
    except ValueError as e:
        # 只有"码不存在"这类输错才计数；已过期/已用完/自己已用过不算暴力破解
        if "不存在" in str(e):
            security.redeem_limiter.record_failure(limit_key)
        raise HTTPException(status_code=400, detail=str(e))
    security.redeem_limiter.reset(limit_key)
    user = db.get_user_by_id(current_user["id"])
    return RedeemResponse(credits_added=result["credits"], total_credits=user["credits"])


@router.get("/api/redeem/rules")
def get_redeem_rules():
    """公开的兑换规则摘要：前端据此提示「每人最多兑换 N 个」等信息"""
    rules = redeem_rules.get_rules()
    return {
        "per_user_limit": rules["per_user_limit"],
        "default_valid_days": rules["default_valid_days"],
        "hint": (
            f"每个账号最多可兑换 {rules['per_user_limit']} 个兑换码"
            if rules["per_user_limit"] > 0 else "兑换码数量不限，每个码的有效期以发放时为准"
        ),
    }


@router.get("/api/packages")
def get_packages():
    return {"packages": payment.list_packages()}


@router.post("/api/orders", response_model=CreateOrderResponse)
def create_order(req: CreateOrderRequest, current_user: dict = Depends(get_current_user)):
    try:
        order = payment.create_order(current_user["id"], req.package_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 如果支付宝已配置（沙盒或正式均可），顺带生成真实支付链接；未配置时仅返回订单信息，
    # 前端此时应该走 mock_pay（仅限非生产环境，见下方端点的环境判断）
    pay_url = None
    if alipay_service.is_configured():
        pay_url = alipay_service.create_payment_url(
            order_id=order["order_id"],
            amount_yuan=order["amount_cents"] / 100,
            subject=f"视频生成额度充值-{req.package_id}",
        )
    return CreateOrderResponse(**order, pay_url=pay_url)


@router.post("/api/payment/alipay/notify")
async def alipay_notify(request: Request):
    """
    支付宝异步回调地址（ALIPAY_NOTIFY_URL要指向这里）。验签通过后才会给订单加额度，
    防止任何人伪造回调白嫖额度。这个接口在sandbox和生产环境都应该保持开启——
    它和mock_pay不是一回事，不能混为一谈去禁用。
    """
    form = await request.form()
    data = dict(form)
    if not alipay_service.verify_callback(dict(data)):
        raise HTTPException(status_code=400, detail="签名验证失败")
    if data.get("trade_status") in ("TRADE_SUCCESS", "TRADE_FINISHED"):
        db.mark_order_paid(data["out_trade_no"], provider_transaction_id=data.get("trade_no"))
    return "success"  # 支付宝要求收到"success"字符串才会停止重试回调


@router.post("/api/orders/{order_id}/mock_pay")
def mock_pay_order(order_id: str, current_user: dict = Depends(get_current_user)):
    """
    【仅开发/测试环境可用，生产环境直接403拒绝】
    这不再是"靠注释提醒自己记得删"，而是运行时强制检查 config.IS_PRODUCTION，
    生产环境下这个接口即使部署上去了也无法被调用。
    """
    if config.IS_PRODUCTION:
        raise HTTPException(status_code=403, detail="该接口仅限开发/测试环境使用")
    if not payment.mock_pay(order_id):
        raise HTTPException(status_code=400, detail="订单不存在或已处理过")
    user = db.get_user_by_id(current_user["id"])
    return {"ok": True, "credits": user["credits"]}


@router.get("/api/usage", response_model=UserUsageStats)
def get_usage(current_user: dict = Depends(get_current_user)):
    stats = db.get_user_usage_stats(current_user["id"])
    return UserUsageStats(**stats, credits=current_user["credits"])


