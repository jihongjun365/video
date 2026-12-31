import { NextRequest, NextResponse } from "next/server";

/**
 * 同域 API 代理：替代裸 rewrite。
 *
 * 为什么不用 next.config.js 的 rewrites 直接转发 /api/*？
 * 当后端容器没启动 / 正在重启 / 启动检查失败退出时，Next 的 rewrite 会直接返回
 * 纯文本 "Internal Server Error"（500），这个响应根本没经过 FastAPI 的 JSON 异常处理器，
 * 前端 parseApiResponse 只能报 `Unexpected token 'I', "Internal S"... is not valid JSON`。
 * 这里显式 catch 上游连接失败并返回结构化 JSON 503，让错误可读、可定位。
 */
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const BACKEND_BASE = (process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000").replace(/\/$/, "");

async function proxy(req: NextRequest, ctx: { params: { path: string[] } }): Promise<NextResponse> {
  const path = ctx.params.path.join("/");
  const target = `${BACKEND_BASE}/api/${path}${req.nextUrl.search}`;

  const headers = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const authorization = req.headers.get("authorization");
  if (authorization) headers.set("authorization", authorization);
  const accept = req.headers.get("accept");
  if (accept) headers.set("accept", accept);

  const hasBody = req.method !== "GET" && req.method !== "HEAD";
  const body = hasBody ? await req.arrayBuffer() : undefined;

  try {
    const upstream = await fetch(target, {
      method: req.method,
      headers,
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(60_000),
    });
    const payload = await upstream.arrayBuffer();
    const respHeaders = new Headers();
    const respType = upstream.headers.get("content-type");
    if (respType) respHeaders.set("content-type", respType);
    const disposition = upstream.headers.get("content-disposition");
    if (disposition) respHeaders.set("content-disposition", disposition);
    return new NextResponse(payload, { status: upstream.status, headers: respHeaders });
  } catch (e: any) {
    const reason = e?.name === "TimeoutError" ? "连接超时" : "连接被拒绝或后端未启动";
    return NextResponse.json(
      {
        detail:
          `前端无法访问后端服务（${BACKEND_BASE}/api/${path}）：${reason}。` +
          "常见原因是 backend 在生产启动检查阶段退出：请确认 backend/.env 已配置真实随机的 APP_SECRET_KEY、" +
          "ADMIN_EMAILS、真实域名的 CORS_ALLOWED_ORIGINS、CONTENT_MODERATION_API_URL 与 CONTENT_MODERATION_API_KEY" +
          "（联调阶段可临时设 APP_ENV=development）；然后执行 docker compose logs --tail=80 backend 查看具体原因。",
      },
      { status: 503, headers: { "content-type": "application/json; charset=utf-8" } }
    );
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
export const OPTIONS = proxy;
