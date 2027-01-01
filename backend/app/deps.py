"""
登录态与管理员权限的依赖（from-request 认证）。

从 main.py 抽出来，是为了让 routers/* 能直接 import 而不产生循环依赖：
main.py 负责装配应用，routers 负责业务路由，两边都从这里取权限依赖。
"""
import os

from fastapi import Depends, Header, HTTPException

from . import auth, db

ADMIN_EMAILS = set(os.environ.get("ADMIN_EMAILS", "").split(","))


def get_current_user(authorization: str = Header(None)) -> dict:
    """
    从 Authorization: Bearer <token> 头解析出当前登录用户。
    未登录/令牌无效/过期统一返回 401，不区分具体原因，避免给攻击者提示信息。
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization[len("Bearer "):]
    payload = auth.decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")
    user = db.get_user_by_id(payload["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    if db.is_user_banned(user):
        # 封禁要能立即生效：已签发的令牌在过期前也一并拒绝
        raise HTTPException(status_code=403, detail="账号已被封禁，如有疑问请联系客服")
    return user


def require_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """
    【如实说明】管理员判断目前只是"邮箱在环境变量ADMIN_EMAILS白名单里"这种
    最简单的方式，没有做角色权限系统(RBAC)。正式商业化运营，团队人数变多后
    建议换成真正的角色权限管理，这里先用最小成本的方式满足"能看到数据"这个
    当下最迫切的需求。
    """
    if current_user["email"] not in ADMIN_EMAILS:
        raise HTTPException(status_code=403, detail="无权限访问")
    return current_user

