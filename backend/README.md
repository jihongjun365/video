# 后端 MVP —— 一句话生成口播视频 API

基于 PRD《AI数字人口播视频生成—技术评估与实现PRD》第七/八/十章验证过的技术路线实现：
结构化分镜数据驱动渲染 + 风格注册机制（StylePack）+ FFmpeg 正确编码参数。

## 目录结构

```
backend/
  app/
    main.py            FastAPI 入口，3个核心接口
    pipeline.py         任务编排：文案->分镜->TTS->渲染->导出->质检
    script_builder.py   文案拆分场景 + 字幕时间戳估算（MVP简化方案，见文件内注释）
    styles.py            风格注册表（StylePack），新增风格只需改这个文件
    renderer.py           Pillow逐帧渲染器，按StylePack参数绘制，不感知具体风格细节
    tts.py                edge-tts封装，失败自动回退静音占位
    ffmpeg_export.py      FFmpeg导出+质检，用了PRD第七章修复后的正确编码参数
    schemas.py            Pydantic请求/响应模型
  storage/              生成的视频文件存放目录（运行后自动产生）
  requirements.txt
```

## 快速开始

```bash
cd backend
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

# 必须确认服务器上有中文字体，否则 renderer.py 会报错，见下方"部署注意事项"

uvicorn app.main:app --reload --port 8000
```

启动后访问 `http://localhost:8000/docs` 可以看到自动生成的接口文档，直接在页面上测试：
1. `POST /api/generate`，body 填 `{"text": "你好，这是一条测试文案。", "style_id": "card_host"}`，拿到 `task_id`
2. `GET /api/tasks/{task_id}` 轮询状态，`status` 变成 `done` 后 `video_url` 字段就是生成的视频地址

## 部署注意事项（务必看，直接影响能不能跑通）

1. **中文字体**：`renderer.py` 依赖服务器上存在中文字体文件，`FONT_CANDIDATES` 里列的是 Linux 常见路径，实际部署前请用 `fc-list :lang=zh` 确认服务器上的字体路径，或者把一个 `.ttf/.ttc` 字体文件放进项目（比如 `backend/assets/fonts/`）并把路径加入 `FONT_CANDIDATES` 列表第一位。

2. **FFmpeg 必须是标准/完整版**：`ffmpeg_export.py` 用的是 `libx264 + crf` 参数，这是本项目在受限沙盒环境验证 PoC 时发现的真实坑——沙盒自带的裁剪版 FFmpeg 不支持这些参数。生产服务器用 `apt install ffmpeg` 或官网下载完整构建，一般没问题，但建议先跑一次 `ffmpeg -encoders | grep 264` 确认 `libx264` 在列。

3. **edge-tts 需要公网访问**：如果服务器在国内且无法访问境外网络，`tts.py` 会自动回退到静音占位（流程不会中断，但生成的视频没有真实配音）。生产环境建议换成阿里云/火山引擎的国内 TTS 服务，只需要改 `tts.py` 的 `synthesize_speech()` 实现，不用改 `pipeline.py` 的调用方式。

4. **任务状态存在内存里**：`pipeline.TASKS` 是进程内字典，重启服务会丢失所有任务记录，多进程部署（比如多个 uvicorn worker）也会导致任务状态不一致。这是 MVP 的已知简化，量产前请换成 Redis 存状态、Celery/RQ 做任务队列。

5. **字幕时间戳是估算的**：MVP 版本按"音频总时长 / 字符数"均匀分配每个字的时间戳，不是真正的语音对齐，所以逐词高亮会有轻微的早晚误差。PRD 第八章给了用 faster-whisper 做字级强制对齐的方案，是明确的下一步升级项。

## 已验证但本版本未集成的模块

- 人像抠图/数字人图层合成（RVM/MODNet）—— 需要GPU环境，PRD第二章有选型评估
- HyperFrames风格的图解类元素（清单/仪表盘/对话气泡/手机边框人像位）—— PRD第九章有渲染函数验证过，这个MVP先只接入了"卡片口播风/大字快闪风/图标动画风"3种相对简单的风格，图解类风格作为下一阶段扩展项
