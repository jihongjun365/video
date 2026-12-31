/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // /api/* 由 app/api/[...path]/route.ts 显式代理，上游不可用时返回结构化 JSON 503
  // （裸 rewrite 在后端容器未启动时会吐出纯文本 Internal Server Error，前端无法解析）
  async rewrites() {
    const backendUrl = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";
    return [
      { source: "/storage/:path*", destination: `${backendUrl}/storage/:path*` },
    ];
  },
};

module.exports = nextConfig;
