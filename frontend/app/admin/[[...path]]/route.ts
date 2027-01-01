import { NextRequest, NextResponse } from "next/server";

/**
 * 运营管理端反向代理：让运营同学可以用主域名访问 /admin，而不必记住后端 8000 端口。
 *
 * 管理端本身是后端 `backend/app/admin_console.py` 里的独立 FastAPI 子应用
 * （服务端渲染 HTML，不参与 Next.js 构建）。这里只做透明转发：
 *  - 原样转发 Cookie（管理员登录态存在 HttpOnly Cookie 里）
 *  - 原样转发表单 body 与 content-type
 *  - 回传上游的 Set-Cookie，保证登录/退出正常
 *
 * 安全：鉴权完全由后端负责（ADMIN_EMAILS 白名单 + HMAC 令牌），
 * 这个代理不缓存、不注入任何权限判断，避免两处逻辑不一致。
 */
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const BACKEND_BASE = (process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000").replace(/\/$/, "");

async function proxy(req: NextRequest, ctx: { params: { path?: string[] } }): Promise<NextResponse> {
  const segments = ctx.params.path ?? [];
  const suffix = segments.length ? `/${segments.join("/")}` : "/";
  const target = `${BACKEND_BASE}/admin${suffix}${req.nextUrl.search}`;

  const headers = new Headers();
  for (const key of ["content-type", "accept", "cookie", "x-forwarded-proto", "user-agent"]) {
    const value = req.headers.get(key);
    if (value) headers.set(key, value);
  }
  headers.set("x-forwarded-proto", req.headers.get("x-forwarded-proto") || req.nextUrl.protocol.replace(":", ""));

  const hasBody = req.method !== "GET" && req.method !== "HEAD";
  const body = hasBody ? await req.arrayBuffer() : undefined;

  try {
    const upstream = await fetch(target, {
      method: req.method,
      headers,
      body,
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(30_000),
    });
    const payload = await upstream.arrayBuffer();
    const respHeaders = new Headers();
    const type = upstream.headers.get("content-type");
    if (type) respHeaders.set("content-type", type);
    const location = upstream.headers.get("location");
    // 后端返回的是绝对路径 /admin/xxx，经代理后依然是同一个前缀，直接透传
    if (location) respHeaders.set("location", location);
    // 可能有多条 Set-Cookie（例如 CSRF token + 登录 session），必须全部透传，
    // 用 get("set-cookie") 只会拿到一条，会导致登录后 CSRF/会话 Cookie 丢一个。
    const setCookies =
      typeof (upstream.headers as any).getSetCookie === "function"
        ? (upstream.headers as any).getSetCookie()
        : [upstream.headers.get("set-cookie")].filter(Boolean);
    for (const cookie of setCookies) {
      respHeaders.append("set-cookie", cookie as string);
    }
    return new NextResponse(payload, { status: upstream.status, headers: respHeaders });
  } catch (e: any) {
    const reason = e?.name === "TimeoutError" ? "连接超时" : "连接被拒绝或后端未启动";
    return new NextResponse(
      `<!doctype html><meta charset="utf-8"><body style="background:#0b0f14;color:#f2f5f8;font-family:sans-serif;padding:40px">
       <h2>运营管理端暂时不可用</h2><p>${reason}（${BACKEND_BASE}）。</p>
       <p style="color:#98a5b3">请检查后端容器：<code>docker compose ps</code> / <code>docker compose logs --tail=50 backend</code></p></body>`,
      { status: 503, headers: { "content-type": "text/html; charset=utf-8" } },
    );
  }
}

export async function GET(req: NextRequest, ctx: { params: { path?: string[] } }) {
  return proxy(req, ctx);
}

export async function POST(req: NextRequest, ctx: { params: { path?: string[] } }) {
  return proxy(req, ctx);
}
