# 后端 MVP —— 一句话生成口播视频 API

基于 PRD《AI数字人口播视频生成—技术评估与实现PRD》第七/八/十章验证过的技术路线实现：
结构化分镜数据驱动渲染 + 风格注册机制（StylePack）+ FFmpeg 正确编码参数。

## 目录结构

```
backend/
  app/
    main.py            FastAPI 入口：只做装配（中间件/异常处理/静态挂载/注册路由）
    deps.py            登录态与管理员依赖（get_current_user / require_admin）
    routers/           按产品域拆分的路由：auth_routes / media / talking_head_routes /
                       catalog / billing / generation / system（拆法见仓库根 README）
    admin/             运营管理端（/admin）按页面拆分：core + pages_auth/overview/users/
                       orders/tasks/redeem/quota/security/rules + 访问守卫与 mount
    admin_console.py   兼容外壳：from app.admin import mount / admin_app / COOKIE_NAME / e
    db/migrations.py   数据库版本与迁移（PRAGMA user_version + 幂等迁移，启动自动补齐）
    expire_media.py    源片/成片过期清理（CLI + 启动自动跑 + 管理端一键，保留期见环境变量）
  tests/conftest.py    测试用临时库（不写开发库 storage/app.db）
    db/                SQLite 数据层，按领域拆包：core（连接/建表）+ users / tasks / queue /
                       orders / ops / settings / codes / stats；__init__ 再导出全部函数，
                       DB_PATH 留在包上（测试 patch.object(db, "DB_PATH") 靠这一点）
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

## P0/P1/P2 改造后的接口与运行说明

### 新增/升级接口

| 接口 | 说明 |
|---|---|
| `GET /api/templates` | 8 个行业模板（话术骨架 + 推荐风格/模式），前端选一次自动配齐 |
| `GET /api/voices` | 音色目录（中文/粤语/多语种，支持 `VOICE_CATALOG_JSON` 扩展商业音色） |
| `GET /api/system/status` | 如实返回内容审核/TTS/AI 标识的真实状态，前端据此提示降级 |
| `GET /api/usage` | 当前用户今日/累计生成次数与余额 |
| `POST /api/generate/batch` | 一次提交 1–10 条文案，逐条审核、原子扣额度，返回 `task_ids` 与 `rejected` |
| `POST /api/generate` | 新增可选 `mode_id` / `template_id`；并发队列保护（满了返回 429）；审核失败明确返回 400/503 |
| `GET /api/tasks/{id}` | 任务状态改为 SQLite 持久化，新增 `tts_provider`/`mode_id`/`template_id`/`ai_disclosure` |
| `GET /api/history` | 联查持久化状态，服务重启后仍显示 done/failed |
| `POST /api/extract` | 新增 `structure` 字段：本地启发式结构拆解（非 AI 语义分析）+ 原创提醒 |

### 关键环境变量（见 `.env.example`）

- **内容审核（生产必填）**：`CONTENT_MODERATION_API_URL` / `CONTENT_MODERATION_API_KEY`；
  网关协议 `POST {"text"}` → `{"pass": bool, "reason"?: str}`，部署方映射到阿里云内容安全/腾讯云天御官方 SDK。
  开发环境未配置时只做基础格式检查并明确 warning；生产环境未配置或调用失败直接 503（fail-closed）。
- **商业 TTS**：`TTS_PROVIDER=auto` + `TTS_API_URL`/`TTS_API_KEY`/`TTS_MODEL`/`TTS_VOICE`；
  降级链：商业网关 → edge-tts → 静音，返回值始终带 `is_real_tts` 与 `provider`。
- **AI 生成内容标识**：`AI_CONTENT_PROVIDER_NAME` / `AI_CONTENT_PROVIDER_CODE`；
  全风格显式「AI生成」+ MP4 `-metadata` 隐式标识。国标附录 E 精确字段名需法务上线前核对。
- **队列保护**：`MAX_CONCURRENT_RENDERS`（默认 2，排队上限按 5 倍且至少 10 推导）。

### 运行测试（不需要 FFmpeg / GPU / 外部密钥）

```bash
cd backend
python -m unittest discover -s tests -v
```

覆盖：两套渲染器显式标识像素级验证、隐式标识元数据与 FFmpeg 参数、审核网关与生产 fail-closed、
TTS 降级链、持久化状态机与原子批量扣额度、FastAPI 注册/单条/批量/历史/上传闭环。

### 修复的既有缺陷

- 未捕获异常以前返回 Starlette 纯文本 `Internal Server Error`，导致前端 `res.json()` 报
  `Unexpected token 'I', "Internal S"... is not valid JSON`；现已加全局异常处理器统一返回 JSON
  `{"detail": "服务器内部错误，请查看后端日志"}` 并在服务端打印堆栈；前端也统一使用
  `frontend/lib/api.ts` 安全解析非 JSON 响应并显式提示。
- `POST /api/upload_portrait` 原先缺少 `return`，会导致响应模型校验失败；现已修复。
- 简单风格生成失败时原先在内部吞掉异常，导致用户被扣额度却不退款；现统一由 `run_pipeline` 处理并退额度。
- 前端 `page.tsx` 原有 JSX 引号转义错误与 `VideoResult` 类型不匹配（TS 编译失败）；现已修复并通过 `tsc --noEmit`。

## 已验证但本版本未集成的模块

- 人像抠图/数字人图层合成（RVM/MODNet）—— 需要GPU环境，PRD第二章有选型评估
- HyperFrames风格的图解类元素（清单/仪表盘/对话气泡/手机边框人像位）—— PRD第九章有渲染函数验证过，这个MVP先只接入了"卡片口播风/大字快闪风/图标动画风"3种相对简单的风格，图解类风格作为下一阶段扩展项
