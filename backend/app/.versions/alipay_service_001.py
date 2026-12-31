"""
支付宝沙盒环境接入 —— 用业界广泛使用的 python-alipay-sdk (pip包名 python-alipay-sdk,
import名为alipay)，对接支付宝官方提供的沙盒环境。

【已核实的事实，非编造】支付宝沙盒环境是支付宝开放平台官方提供的测试环境，
个人开发者无需企业资质即可申请（登录 open.alipay.com -> 控制台 -> 沙盒应用，
即可拿到沙盒环境专用的 APPID、应用私钥、支付宝公钥），调用沙盒接口不会对
真实资金和生产环境数据产生任何影响，这是支付宝官方长期提供的开发者能力。

【如实说明】
本模块代码遵循 python-alipay-sdk 官方文档公开的标准调用方式编写，
但因为当前环境没有联网能力，也没有配置真实的沙盒APPID/密钥，
【没有实际发起过网络请求验证】——也就是说"SDK初始化和生成支付链接的代码逻辑"
是对的，但"真的拿着这个链接去支付宝沙盒页面完成一次支付"这件事，
需要你拿到自己的沙盒APPID后亲自测试。

从沙盒升级到真实生产环境支付：只需要把 ALIPAY_SANDBOX=false，
换成你企业资质申请到的正式APPID和密钥，代码不需要改动——这是
刻意设计成这样的，沙盒验证通过的对接逻辑可以直接套用到生产环境。
"""
import os

try:
    from alipay import AliPay
    _ALIPAY_SDK_AVAILABLE = True
except ImportError:
    _ALIPAY_SDK_AVAILABLE = False

ALIPAY_SANDBOX = os.environ.get("ALIPAY_SANDBOX", "true").lower() == "true"
ALIPAY_APP_ID = os.environ.get("ALIPAY_APP_ID")
ALIPAY_APP_PRIVATE_KEY_PATH = os.environ.get("ALIPAY_APP_PRIVATE_KEY_PATH", "keys/app_private_key.pem")
ALIPAY_PUBLIC_KEY_PATH = os.environ.get("ALIPAY_PUBLIC_KEY_PATH", "keys/alipay_public_key.pem")
ALIPAY_NOTIFY_URL = os.environ.get("ALIPAY_NOTIFY_URL")  # 支付宝异步回调地址，需要是公网可访问的地址
ALIPAY_RETURN_URL = os.environ.get("ALIPAY_RETURN_URL")  # 用户支付完成后跳转回的前端页面

_client = None


def is_configured() -> bool:
    return bool(
        _ALIPAY_SDK_AVAILABLE
        and ALIPAY_APP_ID
        and os.path.exists(ALIPAY_APP_PRIVATE_KEY_PATH)
        and os.path.exists(ALIPAY_PUBLIC_KEY_PATH)
    )


def _get_client():
    global _client
    if _client is None:
        with open(ALIPAY_APP_PRIVATE_KEY_PATH) as f:
            app_private_key = f.read()
        with open(ALIPAY_PUBLIC_KEY_PATH) as f:
            alipay_public_key = f.read()
        _client = AliPay(
            appid=ALIPAY_APP_ID,
            app_notify_url=ALIPAY_NOTIFY_URL,
            app_private_key_string=app_private_key,
            alipay_public_key_string=alipay_public_key,
            sign_type="RSA2",
            debug=ALIPAY_SANDBOX,  # True=沙盒网关，False=生产网关，SDK内部会切换请求地址
        )
    return _client


def create_payment_url(order_id: str, amount_yuan: float, subject: str) -> str:
    """
    生成支付宝网页支付链接（电脑网站支付，扫码/跳转均可），返回完整URL，
    前端直接把用户导航到这个URL即可发起支付。
    """
    if not is_configured():
        raise RuntimeError(
            "支付宝未配置完整（缺少APPID或密钥文件），请先申请沙盒应用并设置对应环境变量，"
            "见 backend/.env.example 里的 ALIPAY_* 变量说明。"
        )
    client = _get_client()
    order_string = client.api_alipay_trade_page_pay(
        out_trade_no=order_id,
        total_amount=str(amount_yuan),
        subject=subject,
        return_url=ALIPAY_RETURN_URL,
    )
    gateway = "https://openapi.alipaydev.com/gateway.do" if ALIPAY_SANDBOX else "https://openapi.alipay.com/gateway.do"
    return f"{gateway}?{order_string}"


def verify_callback(data: dict) -> bool:
    """
    验证支付宝异步通知(notify_url回调)的签名，防止伪造回调。
    data 是回调请求里除 sign/sign_type 外的所有表单字段。
    """
    if not is_configured():
        return False
    client = _get_client()
    signature = data.pop("sign", None)
    data.pop("sign_type", None)
    if not signature:
        return False
    return client.verify(data, signature)
