#!/usr/bin/env bash
# 一键排查「前端 500 / 503、无法访问后端」问题；不会打印任何密钥明文。
# 用法：cd <项目目录> && bash scripts/diagnose.sh
set -u

echo "================ 1. 当前目录与 compose 文件 ================"
pwd
ls -l docker-compose.yml backend/.env 2>&1 || true

echo
echo "================ 2. 容器状态 ================"
docker compose ps -a 2>&1 || docker-compose ps -a 2>&1 || echo "docker compose 不可用或未找到 compose 文件"

echo
echo "================ 3. 后端最近日志（看启动检查报错） ================"
docker compose logs --tail=60 backend 2>&1 || docker-compose logs --tail=60 backend 2>&1 || true

echo
echo "================ 4. backend/.env 生产配置自检（只显示是否缺失，不显示密钥） ================"
ENV_FILE="backend/.env"
if [ -f "$ENV_FILE" ]; then
  get_val() { grep -E "^${1}=" "$ENV_FILE" | head -n1 | cut -d= -f2- | sed 's/^["'\'']//;s/["'\'']$//' || true; }
  app_env="$(get_val APP_ENV)"
  secret="$(get_val APP_SECRET_KEY)"
  admins="$(get_val ADMIN_EMAILS)"
  cors="$(get_val CORS_ALLOWED_ORIGINS)"
  mod_url="$(get_val CONTENT_MODERATION_API_URL)"
  mod_key="$(get_val CONTENT_MODERATION_API_KEY)"
  echo "APP_ENV=${app_env:-未设置}"
  if [ "$app_env" = "production" ]; then
    [ ${#secret} -ge 32 ] && ! echo "$secret" | grep -qiE "change-me|changeme|your-|example|replace-me" \
      && echo "APP_SECRET_KEY: 已配置(长度 ${#secret})" || echo "APP_SECRET_KEY: ❌ 需 secrets.token_hex(32) 生成的真实随机密钥"
    [ -n "$admins" ] && echo "ADMIN_EMAILS: 已配置" || echo "ADMIN_EMAILS: ❌ 未配置"
    [ -n "$cors" ] && [ "$cors" != "*" ] && echo "CORS_ALLOWED_ORIGINS: 已配置" || echo "CORS_ALLOWED_ORIGINS: ❌ 需真实前端域名"
    [ -n "$mod_url" ] && echo "CONTENT_MODERATION_API_URL: 已配置" || echo "CONTENT_MODERATION_API_URL: ❌ 未配置"
    [ -n "$mod_key" ] && echo "CONTENT_MODERATION_API_KEY: 已配置" || echo "CONTENT_MODERATION_API_KEY: ❌ 未配置"
    echo "提示：尚未接入专业审核网关时，联调可临时将 APP_ENV 改为 development（不可用于正式上线）。"
  else
    echo "当前非 production 环境，生产强制检查未启用。"
  fi
else
  echo "❌ 缺少 backend/.env，可复制 backend/.env.example 并填写后重启容器。"
fi

echo
echo "================ 5. 连通性 ================"
echo "宿主机 8000："
curl -sS -m 3 -i http://127.0.0.1:8000/api/health 2>&1 | head -n 8 || true
echo "前端容器内访问 backend:8000："
if docker compose version >/dev/null 2>&1; then
  docker compose exec -T frontend wget -qO- http://backend:8000/api/health 2>&1 | head -n 5 || true
else
  echo "（未安装 docker compose v2 插件，跳过容器内网检查；可直接执行 docker-compose exec -T frontend wget -qO- http://backend:8000/api/health）"
fi

echo
echo "================ 建议修复顺序 ================"
echo "1) 按上面缺失项修正 backend/.env；2) git fetch + git reset --hard origin/arena/f7ca39cd-video；"
echo "3) docker compose up -d --build --force-recreate；4) 再执行本脚本复查。"
