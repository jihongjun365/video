FROM node:20-slim AS builder
WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
# next.config.js 的 rewrites 在构建期也会读取 NEXT_PUBLIC_API_BASE；
# 在 compose 网络内默认指向 backend:8000，避免回落到 localhost:8000 导致代理 500
ARG NEXT_PUBLIC_API_BASE=http://backend:8000
ENV NEXT_PUBLIC_API_BASE=${NEXT_PUBLIC_API_BASE}
RUN npm run build

FROM node:20-slim
WORKDIR /app
COPY --from=builder /app ./
EXPOSE 3000
CMD ["npm", "start"]
