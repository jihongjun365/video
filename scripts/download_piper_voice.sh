#!/usr/bin/env bash
# 下载 Piper 中文语音模型（免费、MIT、离线合成；edge-tts 不可用时的兜底配音）
#
# 用法：
#   bash scripts/download_piper_voice.sh                    # 默认 zh_CN-huayan-medium，走 hf-mirror
#   PIPER_VOICE=zh_CN-huayan-x_low bash scripts/download_piper_voice.sh
#   PIPER_BASE_URL=https://huggingface.co/rhasspy/piper-voices/resolve/main bash scripts/download_piper_voice.sh
#
# 说明：Hugging Face 官方域名在境内基本不可用，默认改用 hf-mirror.com 镜像；
#       模型放到 backend/models/piper/，compose 里已把 backend/models 挂载到容器 /app/models。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VOICE="${PIPER_VOICE:-zh_CN-huayan-medium}"
BASE_URL="${PIPER_BASE_URL:-https://hf-mirror.com/rhasspy/piper-voices/resolve/main}"
DEST_DIR="${PIPER_VOICE_DIR:-${REPO_ROOT}/backend/models/piper}"

# zh_CN-huayan-medium -> zh/zh_CN/huayan/medium/zh_CN-huayan-medium
LANG_CODE="${VOICE%%-*}"           # zh_CN
REST="${VOICE#*-}"                 # huayan-medium
NAME="${REST%%-*}"                 # huayan
QUALITY="${REST#*-}"               # medium
LANG_FAMILY="${LANG_CODE%%_*}"     # zh
URL_BASE="${BASE_URL}/${LANG_FAMILY}/${LANG_CODE}/${NAME}/${QUALITY}/${VOICE}"

mkdir -p "${DEST_DIR}"

for suffix in ".onnx" ".onnx.json"; do
  out="${DEST_DIR}/${VOICE}${suffix}"
  if [ -f "${out}" ]; then
    echo "已存在 ${out}"
    continue
  fi
  echo "==> 下载 ${URL_BASE}${suffix}"
  curl -fL --retry 3 --connect-timeout 20 -o "${out}.part" "${URL_BASE}${suffix}"
  mv "${out}.part" "${out}"
done

ls -lh "${DEST_DIR}/${VOICE}.onnx" "${DEST_DIR}/${VOICE}.onnx.json"
cat <<EOF

✅ 语音模型就绪。启用方式（backend/.env）：
   TTS_PROVIDER=auto          # 商业网关 -> edge-tts -> Piper -> 静音
   PIPER_VOICE=${VOICE}
   # PIPER_VOICE_DIR=/app/models/piper
   # PIPER_AUTO_DOWNLOAD=0    # 生产建议关掉自动下载，只用预先放好的模型

还需要镜像里装了 piper-tts：
   docker compose build --build-arg INSTALL_PIPER=1 backend
EOF
