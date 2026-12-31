FROM python:3.11-slim

# 中文字体 + ffmpeg 是两个最容易在部署时踩坑的依赖，在这里一次性装好
RUN apt-get update && apt-get install -y \
    ffmpeg \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# renderer.py / hyperframes_renderer.py 里的字体候选路径没有包含Debian的
# Noto CJK字体路径，部署用这个Dockerfile的话，需要把以下路径加入FONT_CANDIDATES：
#   /usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc
# 这里直接写在注释里提醒，而不是默默指望它能自动匹配上。

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
