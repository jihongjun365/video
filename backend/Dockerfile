FROM python:3.11-slim

# 大陆部署：把 Debian apt 源换成清华镜像（Debian 12+ 为 deb822 格式的 debian.sources）
RUN for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do \
        [ -f "$f" ] || continue; \
        sed -i \
            -e 's|http://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' \
            -e 's|https://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' \
            -e 's|http://security.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' \
            -e 's|https://security.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' \
            "$f"; \
    done

# 中文字体 + ffmpeg 是两个最容易在部署时踩坑的依赖，在这里一次性装好
# 网络慢时同样放宽 apt 的超时与重试，避免构建中途失败
RUN apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=120 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=120 install -y \
    ffmpeg \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .

# PyPI 官方源在大陆访问很慢，pip 默认 15 秒读取超时会在解析依赖阶段直接报
# ReadTimeoutError（files.pythonhosted.org: Read timed out）。
# 默认使用清华镜像，并放宽超时/增加重试；需要换源时可用 --build-arg 覆盖，例如：
#   docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple backend
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
RUN pip install --no-cache-dir --prefer-binary \
    --timeout 120 --retries 10 \
    --index-url "${PIP_INDEX_URL}" \
    -r requirements.txt

# 可选：本地离线 TTS（Piper，MIT）。体积约 +50MB，默认不装；
# 需要 edge-tts 失败时的离线兜底时：docker compose build --build-arg INSTALL_PIPER=1 backend
ARG INSTALL_PIPER=0
COPY requirements-optional.txt ./
RUN if [ "$INSTALL_PIPER" = "1" ]; then \
        pip install --no-cache-dir --prefer-binary --timeout 120 --retries 10 \
            --index-url "${PIP_INDEX_URL}" -r requirements-optional.txt; \
    fi

COPY . .

# 字体：上面装的 fonts-noto-cjk 提供 /usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc，
# 已在 renderer.FONT_CANDIDATES 中列出，所以镜像里优先用系统字体。
# 若你的镜像裁剪掉了系统字体：设置 CJK_FONT_PATH，或进容器跑
#   python scripts/fetch_cjk_font.py      （下载到 /app/assets/fonts，不入库）
# 自测（应输出一个**真的能画中文**的字体路径）：
#   docker compose exec backend python -c "from app import renderer; p=renderer._resolve_font_path(); print(p, renderer.font_renders_cjk(p))"


EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
