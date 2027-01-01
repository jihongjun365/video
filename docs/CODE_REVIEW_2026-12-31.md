# 代码评审与重构报告（2026-12-31）

> **方法说明（如实）**：本报告按 `.claude/skills/project-code-review/SKILL.md` 的**四个视角**分头评审，
> 每个视角独立取证（`文件:行` + 触发条件），最后合并分级。
> 需要说清楚的是：这四遍评审由**同一个模型**分四次独立跑完，不是四个不同厂商的模型交叉打分。
> 如果你要的是"多模型互相挑刺"，需要额外的模型 API 凭证；那种做法的价值在于模型偏差不同，能多抓一些长尾问题。
>
> 本次改造的原则：**先加护栏，再动刀**。没有 CI/lint 的仓库直接重构，改坏了没人知道 —— 所以护栏与修复同批交付。

## 结论速览

| 级别 | 数量 | 处理 |
|---|---|---|
| P0（安全/合规/资损） | 0 | 未发现新的红线问题（审核、AI 标识、mock_pay 三处均仍受控） |
| P1（特定条件必错 / 显著妨碍维护） | 5 | 本轮修复 4 项，1 项（渲染 worker 化）列为下一轮 |
| P2（结构优化，不修也能跑） | 9 | 记入待办，已在下方标注 |

---

## 视角一：安全与权限

### [P1] ✅ 已修 · `/api/extract` 匿名可用，等于免费代理

- **证据**：`backend/app/main.py:673`（改造前 `def extract_video(req: ExtractRequest):`，无 `Depends`）
- **触发条件**：任何人 `POST /api/extract {"share_text": "https://v.douyin.com/..."}`，服务端就会**出站**去抓该页面。
- **危害**：拿我们的出口 IP 刷第三方站点（被封风险）、白嫖服务器资源、配合畸形输入做 SSRF 探测。
- **修法**：函数签名加 `current_user: dict = Depends(get_current_user)`；前端 `SourcePicker.tsx` 的提取请求补 `Authorization` 头；
  删掉从未被引用的 `ExtractPanel.tsx`（另一份同样漏鉴权的调用者，属死代码）。
- **回归**：`backend/tests/test_api_auth_coverage.py::test_extract_requires_login`

### [P1] ✅ 已加 · 写接口鉴权没有结构化护栏

- **证据**：权限靠每个函数自己写 `Depends(get_current_user)`，没有集中守卫；本轮之前 `/api/extract` 就是这么漏掉的。
- **修法**：`test_api_auth_coverage.py` 遍历 `app.routes` 里所有 `/api` 下的写方法，递归检查依赖树是否包含 `get_current_user`；
  白名单只允许 `register / login / payment/alipay/notify` 三个（且断言白名单条目必须真实存在，防止"僵尸白名单"悄悄放行）。
- **已验证有效**：故意把 `current_user` 依赖去掉后，测试立即报
  `POST /api/extract` 未鉴权并 FAILED；恢复后 OK。

### [P2] `security.py:178` 静默吞异常

`RateLimiter.reset()` 里 Redis 删除失败直接 `except Exception: pass`，无任何日志。限速器降级到内存时行为会变，
但运维看不到"Redis 掉线"这件事。**建议**：至少 `logger.debug`，或在 `/admin/system` 暴露降级状态。

### [P2] `/api/extract` 出站目标无白名单

即使加了登录，`share_text` 里塞内网地址仍可能让服务端发起请求。当前靠 `video_extract` 内部解析兜底，
**建议**：只允许 `v.douyin.com / douyin.com / kuaishou.com / channels.weixin.qq.com` 前缀，其余 400 直接拒。

### 复核结论（红线三条）

| 红线 | 现状 | 证据 |
|---|---|---|
| 不得关闭/绕过内容审核 | ✅ 未改动 | `content_moderation.py`、`main.py` 的 fail-closed 分支原样保留；`validate_production_config` 无旁路 |
| AI 生成标识必须保留 | ✅ 未改动 | `renderer.py` / `hyperframes_renderer.py` 的 `draw_headline` 与角标绘制未删；本轮只把 `draw.text` 包了 `safe_text` |
| `mock_pay` 生产禁用 | ✅ 未改动 | 改动未触及 `payment.py` 的生产分支 |

---

## 视角二：正确性与边界

### [P1] ✅ 已修（上一轮）· 多行文案导致 Pillow 测量崩溃

证据与修法见 `DEPLOYMENT.md`「常见报错：can't measure length of multiline text」与 `backend/tests/test_multiline_regression.py`。
本报告仅登记：**已闭环**，且带探针回归，新增元素忘记 `safe_text` 会立刻变红。

### [P2] `except Exception` 共 29 处，缺统一日志字段

`ruff` 的 `BLE001` 统计：29 处宽泛捕获。多数在"降级链"里是合理的（TTS 三级降级、异步落库），
但失败原因只拼成字符串塞进 `qc.tts.attempts` / `task_states.error`，没有 request_id、没有耗时。
**建议**：下一轮引入 `logging` + JSON formatter，把 `task_id / stage / elapsed_ms` 作为固定字段。

### [P2] 数据库没有迁移版本号

`db.py:124-135` 靠 `PRAGMA table_info` + 逐列 `ALTER TABLE ... ADD COLUMN` 补齐，属于"能跑但没有历史"的做法：
无法回答"线上现在是什么 schema 版本"，回滚也没有依据。**建议**：加 `schema_version` 表 + 顺序迁移函数。

### [P2] 测试共用一个 SQLite 文件

`backend/tests/*` 全部落到 `backend/storage/app.db`，靠 uuid 后缀隔离数据。一旦某条测试忘了清理，
后续测试会出现"只在全量运行时失败"的幽灵问题。**建议**：`setUp` 里切到临时文件（`tmp_path`），成本很低。

---

## 视角三：性能与并发

### [P1] ✅ 已修（本轮核心）· 渲染阻塞 asyncio 事件循环

- **证据**：`pipeline.py` 是 `async def`，但内部同步调用
  `render_video_frames(...)`（Pillow 逐帧，纯 CPU）、`ffmpeg_export.export_video(...)`（子进程）、
  `_concat_audio(...)`（读文件拼接）、`_asr_align_scene(...)`、`probe_video(...)`。
- **后果**：一条视频渲染期间，**整个 API 进程**（含 `/api/health`、登录、任务状态轮询）全部排队。
  这正是"点了生成以后整个页面卡死"的根因之一（另一个是前端没做轮询分级）。
- **修法**：全部改成 `await asyncio.to_thread(...)`：
  `pipeline.py:126 / 129 / 138 / 181 / 204 / 214 / 218 / 225 / 236`。
  TTS 链路**本来就已经**正确使用 `asyncio.to_thread`（`tts.py:243 / 272`），本轮不动。
- **回归**：`backend/tests/test_pipeline_nonblocking.py`
  - 心跳协程在渲染期间必须推进 ≥ 5 次（10ms 一跳，渲染 0.3s）；
  - 渲染线程名必须 ≠ 主线程。
  - 已验证有效：把渲染改回同步调用，两条断言分别报「心跳只有 1 次」「MainThread == MainThread」。

### [P1] ⏳ 未修 · 渲染仍在 API 进程内，无法水平扩展

`main.py` 用 `BackgroundTasks` 在 API 进程里跑渲染（`pipeline.run_task`）。现在不阻塞事件循环了，
但**吞吐仍然被单机 CPU 钉死**：`MAX_ACTIVE_TASKS` / `MAX_ACTIVE_TASKS_PER_USER` 本质是"限制并发以免把唯一的机器打死"。
**建议下一轮**：抽独立 worker（Redis 队列 + 单独渲染容器，或 `multiprocessing` 池），API 只负责入队与查状态。
这一步涉及部署拓扑变更，不在本轮"低风险重构"范围内，故明确留作后续。

### [P2] 每次 DB 调用新建 SQLite 连接

`db.py:25` `get_conn()` 每次 `sqlite3.connect`。心跳 60s 一次、前端状态轮询 2s 一次，连接开销虽小但完全可省。
**建议**：线程本地连接复用 + `WAL` 模式（注意：SQLite 写并发仍是单写者，worker 化后要重新评估）。

### [P2] 前端首屏体积

`FactoryPanel.tsx` 542 行、`Workspace.tsx` 415 行同时参与首屏。**建议**：`next/dynamic` 懒加载"日产 100 条"面板。

---

## 视角四：可维护性与可验证性

### [P1] ✅ 已修 · 仓库没有任何 CI / lint / 类型检查

- **证据**：改造前无 `.github/workflows`、无 `pyproject.toml`/`ruff.toml`/`mypy.ini`、无 eslint 配置；
  `tsc --noEmit` 靠人工记得跑。
- **修法**：
  - `.github/workflows/ci.yml`：后端 `ruff check app tests` + `compileall` + 全量单测；前端 `npm ci` + `tsc --noEmit`。
  - `backend/pyproject.toml`：ruff 只开"一定能判对"的规则（`E4/E7/E9/F/I`），刻意不开启风格类规则 ——
    否则会产生几千行无意义 diff，把真正的修改淹掉。
  - 首轮 lint 结果：**65 个真实问题**（25 未用导入、25 导入乱序、6 未用变量、5 空 f-string、4 位置错误），已全部修掉；
    其中 4 个 `F841 未用变量` 被我改成**真断言**（如"CSRF 被拒后余额不能变"），不是简单删掉。
- **回归**：`ruff check app tests` → `All checks passed!`；`python -m unittest discover -s tests` → **196 passed**。

### [P1] ✅ 已修 · 依赖不可复现（无 lockfile）

`frontend/` 没有 `package-lock.json`，`npm install` 每次可能装出不同版本树。
已生成并提交 `frontend/package-lock.json`（`next 14.2.5 / react 18.3.1` 仍精确锁在 `package.json` 指定版本），
CI 改用 `npm ci`。

### [P1] ✅ 已修 · 仓库混入历史副本与死代码

- `backend/app/.versions/`（20 个旧版 .py）、`backend/app/.metadata/`（21 个外部文档工具的 `meta.json`）、
  `frontend/components/.versions/`（8 个旧版 .tsx）、`frontend/app/.metadata/`（2 个）—— **全部删除**（git 历史仍可追溯）。
- `frontend/components/ExtractPanel.tsx`：全仓库**零引用**的死组件，且它的 `/api/extract` 调用没带鉴权头 —— 一并删除。
- **这类文件的实际危害**：`grep textlength` 时会命中 `.versions/renderer_001.py` 这种"已经不存在的实现"，
  上一轮排查多行文案崩溃时就被它们干扰过。

### [P2] 巨型文件与巨型函数

| 文件 | 行数 | 备注 |
|---|---|---|
| `backend/app/admin_console.py` | 1493 | 内联 HTML f-string 模板 + 全部后台路由 |
| `backend/app/main.py` | 798 | 用户端全部 API |
| `backend/app/db.py` | 787 | 所有 SQL |

单函数超 60 行的有 12 个，最长 `db.init_db()` 100 行、`pipeline._run_simple_pipeline()` 92 行、`admin_console.quota_page()` 84 行。
**建议**：按路由前缀拆包（`api/auth.py`、`api/generate.py`、`api/admin/`），`admin_console` 抽出模板渲染函数。
**注意**：拆分本身不产生功能收益，属纯结构改造，应与功能改动分开提交，避免 code review 看不出重点。

### [P2] 重复实现

`renderer.py` 与 `hyperframes_renderer.py` 各自实现「AI生成」角标与字体解析（后者 `from .renderer import get_font` 只借了字体）。
**建议**：抽 `draw_ai_label(draw, xy, font)` 到公共模块，让"标识只能在一个地方改"；但**必须**同时加像素级测试，防止红线（标识丢失）被"重构"掉。

### [P2] 前端零测试

`webapp-testing` 技能已装入 `.claude/skills/`，可直接写 Playwright 脚本做 e2e（登录 → 提交生成 → 轮询到失败态 → 截图）。
本项目沙盒没有 FFmpeg，端到端"出成片"仍需在有 FFmpeg 的环境跑。

---

## 本轮实际改动清单（已验证）

| 类别 | 改动 | 验证 |
|---|---|---|
| 安全 | `/api/extract` 要求登录；前端补鉴权头；删死组件 | `test_api_auth_coverage.py`（3 例） |
| 并发 | 渲染/导出/拼接/ASR/探测全部 `asyncio.to_thread` | `test_pipeline_nonblocking.py`（2 例） |
| 护栏 | CI（后端 lint+测试、前端类型检查）、`pyproject.toml`、`package-lock.json` | 本地等价命令全绿 |
| 清理 | 删除 `.versions/`、`.metadata/`、死组件共 54 个文件 | `ruff` / 单测全绿 |
| 代码卫生 | ruff 65 项清零，4 个"未用变量"改为真断言 | `ruff check` 通过 |
| 文档 | 本报告 + `README` / `DEPLOYMENT` / `ARCHITECTURE_AND_PRODUCT` 同步 | — |

**测试基线**：191 → **196 passed**（后端），前端 `tsc --noEmit` 通过。

## 下一轮建议顺序（按性价比）

1. **渲染 worker 化**（P1，架构）：Redis 队列 + 独立渲染容器；`MAX_ACTIVE_TASKS` 从"保命措施"变成真正的调度参数。
2. **schema 迁移版本号**（P2，但影响可回滚性）：`schema_version` 表 + 顺序迁移。
3. **结构化日志**（P2）：`task_id / stage / elapsed_ms` 固定字段，配合 `/admin/system` 暴露。
4. **拆巨型文件**（P2）：`admin_console.py` → 模板函数；`main.py` → 路由包。单独立 PR，不夹带功能。
5. **前端 e2e**（P2）：用 `webapp-testing` 技能补 Playwright 冒烟，防"后端绿、前端白屏"。
