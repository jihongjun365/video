"""
支付/充值系统 —— 定义套餐、创建订单、处理支付回调加额度。

【架构设计，和 tts.py / llm_extract.py 一致的"真实可测试部分 + 外部依赖部分"分离】
- 套餐定义、订单创建、额度发放逻辑：纯本地数据库操作，不依赖任何外部服务，
  本次已经在沙盒里用 mock 支付流程完整测试过。
- 真实收款（支付宝/微信支付）：需要你自己的企业商户号和API密钥，这是
  任何人都没法替你办的资质问题，代码这边留好了清晰的对接点（见
  real_payment_webhook函数的注释），不是空话，是指出具体要改哪个函数。

【重要澄清】这是独立H5网页应用，不是微信小程序，不受小程序"虚拟支付
全终端接入"那套限制（那是苹果/微信对小程序内虚拟商品的专属规则），
可以直接走支付宝/微信支付的网页端扫码支付（俗称"当面付"/"Native支付"），
对接流程比小程序支付简单。
"""
import uuid

from . import db

# 套餐定义：价格用"分"为单位存储，避免浮点数误差（这是支付系统的基本常识，
# 绝对不要用float存金额）
CREDIT_PACKAGES = {
    "pkg_trial": {"name": "体验包", "credits": 10, "amount_cents": 990},     # 9.9元/10次
    "pkg_basic": {"name": "基础包", "credits": 50, "amount_cents": 3900},    # 39元/50次
    "pkg_pro": {"name": "专业包", "credits": 200, "amount_cents": 12900},    # 129元/200次
    "pkg_studio": {"name": "工作室包", "credits": 1000, "amount_cents": 49900},  # 499元/1000次
}


def list_packages() -> list[dict]:
    return [{"package_id": k, **v} for k, v in CREDIT_PACKAGES.items()]


def create_order(user_id: str, package_id: str, provider: str = "mock") -> dict:
    if package_id not in CREDIT_PACKAGES:
        raise ValueError(f"未知的套餐: {package_id}")
    pkg = CREDIT_PACKAGES[package_id]
    order_id = uuid.uuid4().hex[:16]
    db.create_order(order_id, user_id, package_id, pkg["amount_cents"], pkg["credits"], provider)
    return {"order_id": order_id, "amount_cents": pkg["amount_cents"], "credits": pkg["credits"]}


def mock_pay(order_id: str) -> bool:
    """
    【仅用于开发/测试环境】模拟支付成功，直接标记订单已支付并发放额度。
    正式上线前必须删除这个接口的对外暴露（app/routers/billing.py 里对应路由要加环境判断或直接删掉），
    否则等于让任何人都能免费"假装付款"拿到额度——这是一个真实的安全隐患，
    不是开发便利，上线前务必处理。
    """
    return db.mark_order_paid(order_id, provider_transaction_id="mock_" + uuid.uuid4().hex[:8])


def real_payment_webhook(provider: str, payload: dict) -> bool:
    """
    真实支付网关回调的对接点 —— 目前是未实现的占位函数，不是因为懒，
    是因为这一步必须用你自己申请到的商户号/密钥才能真正对接，没法在这里
    替你造假数据。

    对接时需要做的事（以支付宝为例）：
    1. 申请支付宝开放平台商户账号，拿到 app_id / 私钥 / 支付宝公钥
    2. 用 alipay-sdk-python 生成支付二维码（页面扫码支付），
       下单时调用 create_order() 拿到 order_id，再生成支付宝的支付链接
    3. 支付宝支付成功后会回调你配置的webhook地址，到这个函数里验证签名
       (用支付宝公钥验签，防止伪造回调)，验签通过后调用
       db.mark_order_paid(order_id, provider_transaction_id=支付宝交易号)
    4. 微信支付同理，换成微信支付的SDK和验签方式

    这里不写具体SDK调用代码，是因为没有真实商户号没法测试，写了也是
    没验证过的代码，容易给你埋雷。
    """
    raise NotImplementedError(
        f"{provider} 真实支付回调尚未对接，需要先申请商户资质。"
        "对接步骤见本函数的注释。"
    )
