#!/usr/bin/env bash
# 编译 TinyASR 原生库并准备中文模型（本地免费语音识别，用于字幕对齐/配音质检）
#
# 用法：
#   bash scripts/build_tinyasr.sh              # 默认装到 backend/native/
#   TINYASR_SRC_DIR=/opt/tinyasr bash scripts/build_tinyasr.sh
#
# 依赖：git、cargo（Rust 1.85+，仓库 edition=2024）、gcc、gzip
# 说明：tinyasr 只发 rlib/staticlib，没有 CLI/动态库，本脚本用 gcc 把静态库链接成
#       libtinyasr_cli.so（见 backend/native/tinyasr_cli.c）。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NATIVE_DIR="${REPO_ROOT}/backend/native"
SRC_DIR="${TINYASR_SRC_DIR:-${NATIVE_DIR}/tinyasr}"
MODEL_DIR="${NATIVE_DIR}/models"
UPSTREAM="https://github.com/dkaraush/tinyasr"

for bin in git cargo gcc; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "❌ 缺少 ${bin}。$( [ "${bin}" = cargo ] && echo '请先安装 Rust 工具链：curl https://sh.rustup.rs -sSf | sh -s -- -y' )" >&2
    exit 1
  fi
done

mkdir -p "${NATIVE_DIR}" "${MODEL_DIR}"

if [ ! -d "${SRC_DIR}/.git" ]; then
  echo "==> 克隆 ${UPSTREAM}"
  git clone --depth 1 "${UPSTREAM}" "${SRC_DIR}"
else
  echo "==> 复用已有源码 ${SRC_DIR}"
fi

echo "==> 编译 Rust 静态库（--features c-api，首次约几分钟）"
(cd "${SRC_DIR}" && cargo build --release --features c-api)

LIB_A="${SRC_DIR}/target/release/libtinyasr.a"
if [ ! -f "${LIB_A}" ]; then
  echo "❌ 未找到 ${LIB_A}，编译失败" >&2
  exit 1
fi

echo "==> 链接 C 薄壳 -> ${NATIVE_DIR}/libtinyasr_cli.so"
gcc -O2 -fPIC -shared -I"${SRC_DIR}/include" \
    "${NATIVE_DIR}/tinyasr_cli.c" "${LIB_A}" -lm \
    -o "${NATIVE_DIR}/libtinyasr_cli.so"

echo "==> 准备中文模型与 VAD（模型随仓库一起发布，不依赖 Hugging Face）"
for f in zh.tzf silero_vad.onnx; do
  if [ -f "${MODEL_DIR}/${f}" ]; then
    echo "    已存在 ${f}"
  else
    gzip -dc "${SRC_DIR}/models/${f}.gz" > "${MODEL_DIR}/${f}"
    echo "    解压 ${f}"
  fi
done

echo "==> 自检"
ls -lh "${NATIVE_DIR}/libtinyasr_cli.so" "${MODEL_DIR}/zh.tzf" "${MODEL_DIR}/silero_vad.onnx"
cat <<'EOF'

✅ 构建完成。启用方式（backend/.env）：
   TINYASR_LIB_PATH 默认 backend/native/libtinyasr_cli.so
   TINYASR_MODEL_PATH 默认 backend/native/models/zh.tzf
   TINYASR_VAD_PATH 默认 backend/native/models/silero_vad.onnx
   TINYASR_LANG=zh

Docker 部署请确认这些文件被挂载/打进镜像，否则运行时会如实降级为「字幕按字数估算」。
EOF
