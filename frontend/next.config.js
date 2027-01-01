/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // /api/* 由 app/api/[...path]/route.ts 显式代理，上游不可用时返回结构化 JSON 503
  // （裸 rewrite 在后端容器未启动时会吐出纯文本 Internal Server Error，前端无法解析）
  // 安全响应头：防止被 iframe 套页面（点击劫持）与 MIME 嗅探。
  // 这里**没有**加 CSP —— Next.js 需要 inline/eval 才能跑，写错会把前端整体打挂，
  // 后端 /admin 是纯服务端渲染，那边的 CSP 已经收到最紧（见 app/security_headers.py）。
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "geolocation=(), microphone=(), camera=()" },
        ],
      },
    ];
  },
  async rewrites() {
    const backendUrl = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";
    return [
      { source: "/storage/:path*", destination: `${backendUrl}/storage/:path*` },
    ];
  },
};

module.exports = nextConfig;
