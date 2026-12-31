"""
用户注册 / 登录 / 当前用户

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
from fastapi import APIRouter, Depends, HTTPException, Request

from .. import (
    auth,
    db,
    security,
)
from ..deps import get_current_user
from ..schemas import (
    AuthResponse,
    LoginRequest,
    RegisterRequest,
    UserInfo,
)

router = APIRouter()


@router.post("/api/auth/register", response_model=AuthResponse)
def register(req: RegisterRequest):
    if "@" not in req.email or len(req.password) < 6:
        raise HTTPException(status_code=400, detail="邮箱格式不对，或密码长度不足6位")
    try:
        user = db.create_user(req.email, auth.hash_password(req.password))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    token = auth.create_token(user["id"], user["email"])
    return AuthResponse(access_token=token, email=user["email"], credits=user["credits"])


@router.post("/api/auth/login", response_model=AuthResponse)
def login(req: LoginRequest, request: Request):
    """登录带失败限速：同一 IP/账号连续失败过多会被锁定一段时间（见 security.py）"""
    limit_key = f"{req.email.strip().lower()}|{security.client_key(request, 'login')}"
    retry_after = security.login_limiter.retry_after(limit_key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=f"登录失败次数过多，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
    user = db.get_user_by_email(req.email)
    if not user or not auth.verify_password(req.password, user["password_hash"]):
        security.login_limiter.record_failure(limit_key)
        raise HTTPException(status_code=401, detail="邮箱或密码不正确")
    if db.is_user_banned(user):
        raise HTTPException(status_code=403, detail="账号已被封禁，如有疑问请联系客服")
    security.login_limiter.reset(limit_key)
    token = auth.create_token(user["id"], user["email"])
    return AuthResponse(access_token=token, email=user["email"], credits=user["credits"])


@router.get("/api/auth/me", response_model=UserInfo)
def me(current_user: dict = Depends(get_current_user)):
    return UserInfo(email=current_user["email"], credits=current_user["credits"])


