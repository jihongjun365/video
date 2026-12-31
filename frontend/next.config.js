/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // 开发环境下前端直接跨域请求后端 FastAPI（默认 http://localhost:8000）
  // 正式上线建议改成走同域反向代理，或在这里配置 rewrites 转发 /api/* 到后端地址
  async rewrites() {
    const backendUrl = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";
    return [
      { source: "/api/:path*", destination: `${backendUrl}/api/:path*` },
      { source: "/storage/:path*", destination: `${backendUrl}/storage/:path*` },
    ];
  },
};

module.exports = nextConfig;
