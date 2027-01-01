# 上线前检查清单（Production Checklist）

> 这份清单是"做成要上线的版本"这个要求的落地——分成"代码已经处理好的部分"和
> "必须由你本人去实际完成的部分"，后者没有任何代码能替你做。

## ✅ 代码已经处理好的部分

- [x] `APP_ENV=production` 时强制校验：密钥不能是默认值/占位符（如 `change-me-...`）且长度 >=32 位、CORS不能是`*`、要求配置管理员邮箱、**必须配置专业内容安全审核网关**
- [x] 全部风格导出含「AI生成」显式标识 + MP4 文件元数据隐式标识；生产环境审核服务不可用时直接拒绝请求（fail-closed），不静默放行
- [x] `mock_pay` 接口在生产环境下运行时直接403拒绝，不是"记得删"而是"删不掉也调不通"
- [x] 支付宝沙盒对接代码就绪，切到生产只需换真实APPID/密钥，不用改代码
- [x] AI生成内容强制标识（合规要求）
- [x] 内容安全审核钩子（优先接专业API，无配置时如实降级提示）
- [x] 密码哈希、令牌签名、额度扣减/退款、重复支付回调防护——这几个核心安全逻辑都在沙盒里用真实数据测试过

## ⬜ 必须由你本人完成的部分（任何代码都替代不了）

### 法律与资质
- [ ] 请专业律师/法务审核 `legal/用户协议与隐私政策_草稿.md`，不能直接拿草稿上线
- [ ] ICP备案（网站/应用在中国大陆运营的前提条件）
- [ ] 评估是否需要算法备案（面向公众提供AI生成合成服务）
- [ ] 确认AI生成内容标识的具体形式（文字/位置/显著度）符合最新监管细则，不要只信代码里那行"AI生成"文字就够了

### 支付
- [ ] 申请支付宝沙盒应用（open.alipay.com），测试完整支付流程
- [ ] 评估是否要接入微信支付（当前只做了支付宝）
- [ ] 正式上线前申请企业支付宝商户号（需要营业执照等企业资质）

### 内容安全与合规标识
- [ ] 开通阿里云内容安全或腾讯云天御服务，部署一个符合 `content_moderation.py` 约定的审核网关（`POST {"text"}` → `{"pass", "reason"}`），把 `CONTENT_MODERATION_API_URL` / `CONTENT_MODERATION_API_KEY` 填进 `backend/.env`（生产环境不填无法启动）
- [ ] 按 `ai_disclosure.py` 的元数据字段，对照强制性国标 GB 45438-2025 附录 E 请法务核对精确字段名/编码，并设置真实的 `AI_CONTENT_PROVIDER_CODE`
- [ ] 配置国内商业 TTS（`TTS_API_URL`/`TTS_API_KEY`/`TTS_MODEL`）并确认音色商用授权；未配置时会回退 edge-tts（境外依赖）

### 基础设施
- [ ] 在服务器上运行 `python3 -c "import secrets; print(secrets.token_hex(32))"` 生成真实随机密钥填入 `backend/.env` 的 `APP_SECRET_KEY`（不要用 `backend/.env.example` 里的 `change-me-...` 占位符）；同时把 `ADMIN_EMAILS` 改成真实管理员邮箱、`CORS_ALLOWED_ORIGINS` 改成真实前端域名
- [ ] 把SQLite换成生产级数据库（PostgreSQL/MySQL），当前并发能力有限
- [ ] 把本地存储换成对象存储(OSS/S3)+CDN，视频文件不能一直放在服务器本地磁盘
- [ ] 配置真实域名+HTTPS证书（支付宝回调地址`ALIPAY_NOTIFY_URL`必须是HTTPS）
- [ ] 把内存任务状态(`pipeline.TASKS`)换成Redis，当前多进程部署会状态不一致
- [ ] 日产 100 条场景：默认 `MAX_CONCURRENT_RENDERS=2`、排队上限 10，会在队列中顺序生成；若服务器性能足够，可在 `backend/.env` 适当调高 `MAX_CONCURRENT_RENDERS` 与 `MAX_QUEUED_TASKS`（如 4 / 30），前端批量工厂会自动分批提交并在队列满时等待，不绕过保护

### 内容质量（产品力，不是技术门槛）
- [ ] 评估是否要投入真实人像/数字人能力（当前抠图模型文件没有真的配置过）
- [ ] 评估是否要扩充风格/素材库厚度

## 部署方式

```bash
cd mvp_project
cp backend/.env.example backend/.env    # 按实际情况填写
cp frontend/.env.example frontend/.env.local
# 编辑 backend/.env，把 APP_ENV 改成 production，并补全上面清单里标注的配置项
docker compose up -d --build
```

启动时如果看到类似 `【生产环境配置检查未通过，拒绝启动】` 的报错，说明清单里"法律与资质"之外的安全配置项还没填对，按报错信息逐条修正即可。

### 升级到最新代码后，所有 `/api/*` 都返回 500（后端容器没起来）

如果前端能打开，但 `/api/system/status`、`/api/auth/register` 等**所有**接口都返回纯文本
`Internal Server Error` / `Unexpected token 'I', "Internal S"... is not valid JSON`，说明请求在 Next.js 反向代理处就失败了，后端容器并未正常提供服务。
**注意**：如果看到的是 `服务器返回了非 JSON 响应（HTTP 500）：Internal Server Error`，说明你运行的还是旧版前端镜像（旧 `next.config.js` 裸 rewrite），新版的 `app/api/[...path]/route.ts` 代理在后端不可用时返回的是结构化 JSON 503 并写明具体原因，`parseApiResponse` 能直接展示。
所以出现这种报错时，先确认前端镜像已用最新代码重建（`docker compose up -d --build --force-recreate`），再在服务器上执行：

```bash
docker compose ps
docker compose logs --tail=80 backend
```

**最常见的升级配置变更**：新版 `config.py` 在生产环境（`APP_ENV=production`）强制要求配置专业内容安全审核网关，
没配会直接拒绝启动（这是刻意的安全红线，不是 bug）。按 `backend/.env.example` 补齐：

```bash
CONTENT_MODERATION_API_URL=https://你的审核网关/text_moderation
CONTENT_MODERATION_API_KEY=你的网关密钥
```

如果当前只是**部署联调阶段、尚未正式上线**，可以暂时把 `backend/.env` 的 `APP_ENV` 改回 `development`
（前端会明确提示「未启用专业内容审核」，**不可用于正式上线**），然后重建：

```bash
docker compose up -d --build --force-recreate
```

启动成功后 `docker compose logs backend` 会打印 `[startup] APP_ENV=... | moderation_professional=...` 一行，
且 `curl http://127.0.0.1:8000/api/health` 应返回 `{"ok":true,"ai_disclosure":"AI生成"}`。

### 生成时报「专业审核服务调用失败：Expecting value: line 1 column 1 (char 0)」

说明后端成功连上了 `CONTENT_MODERATION_API_URL`，但网关返回的**不是 JSON**（多半是 HTML 错误页、空响应或服务商控制台页面）。
新版会把 HTTP 状态码、`Content-Type` 与响应前 160 字符写进报错，据此核对网关是否严格实现了约定协议：

```bash
curl -i -X POST "$CONTENT_MODERATION_API_URL" \
  -H "Authorization: Bearer $CONTENT_MODERATION_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"text":"测试文案"}'
# 期望：200 且响应体为 {"pass": true} 或 {"pass": false, "reason": "..."}
```

**生产环境不会因此静默放行**（`AGENT_RULES.md` 规则三：不能临时关闭审核绕过红线）。若尚未接入正式审核网关，仅联调可把 `APP_ENV` 临时改为 `development`，前端会明确提示「未启用专业内容审核」，不可用于正式上线。

### 构建阶段 `pip install` 报 `Read timed out` 怎么办

`backend/Dockerfile` 已针对**大陆部署**做了两件事：
1. 把 Debian apt 源和 PyPI 源默认都换成清华镜像（PyPI 默认 `https://pypi.tuna.tsinghua.edu.cn/simple`），绕开访问 `deb.debian.org` / `files.pythonhosted.org` 慢的问题；
2. 把 pip 的读取超时放宽到 120 秒、重试 10 次（apt 同理），应对偶发抖动。

正常构建即可：

```bash
docker compose up -d --build
```

如果想换成其他镜像（如阿里云 `https://mirrors.aliyun.com/pypi/simple`、中科大 `https://mirrors.ustc.edu.cn/pypi/simple`）或改回官方源 `https://pypi.org/simple`，在项目根目录 `.env` 或 shell 里设置 `PIP_INDEX_URL` 即可（`docker-compose.yml` 已透传给后端构建），也可以用 `--build-arg`：

```bash
export PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
docker compose up -d --build
# 或：docker compose build --build-arg PIP_INDEX_URL=https://pypi.org/simple backend
```

`PIP_INDEX_URL` 只作用于 pip 安装步骤，不会残留到运行中的容器环境里。注意 apt 镜像地址是写在 Dockerfile 里的，换 Debian 源需要改 `backend/Dockerfile` 顶部的 `sed` 规则。

---

## 内容安全审核：收费还是免费？日产 100 条的最低成本方案

**结论：官方 SDK 本身免费开源，云端审核 API 按调用量收费；没有永久免费的商业语义审核，但新用户免费额度足以覆盖日产 100 条的试用，长期成本也只有几元/月。** 不要自建敏感词库冒充专业审核（见 `AGENT_RULES.md` 规则三）。

| 服务商 / 服务 | 免费额度 | 免费期后单价 | 日产 100 条成本估算 |
|---|---|---|---|
| 腾讯云天御「文本内容安全 TMS」（本项目 `MODERATION_PROVIDER=tencent_tms` 直接对接） | 新用户首次开通送 **3000 条**免费试用包，有效期 **15 天** [[2]](https://main.qcloudimg.com/raw/document/product/pdf/1124_122186_cn.pdf) | 按量后付费日结 **25 元/万条** [[2]](https://main.qcloudimg.com/raw/document/product/pdf/1124_122186_cn.pdf) | 15 天 × 100 条 = 1500 条，**全在免费额度内**；之后 3000 条/月 ≈ **7.5 元/月** |
| 阿里云内容安全增强版 `TextModerationPlus`（`MODERATION_PROVIDER=aliyun_green`） | 不调用不收费，无长期免费额度；旧版 1.0 新用户有 31 天内每日 3000 条免费扫描，但**与增强版资源包不共享**且 1.0 需企业认证 [[4]](https://help.aliyun.com/zh/document_detail/477720.html) [[5]](https://help.aliyun.com/zh/document_detail/69806.html) | 基础文本审核 `text_standard` **7.5 元/万次**，大模型版 **20 元/万次** [[1]](https://help.aliyun.com/zh/document_detail/464388.html) [[4]](https://help.aliyun.com/zh/document_detail/477720.html) | 3000 次/月 ≈ **2.25 元/月**（基础版） |
| 腾讯云数据万象 CI 文本审核（需 COS 存储桶绑定，本项目未内置该适配器） | 首次产生用量后送 **10 万次 / 2 个月**免费额度资源包 [[3]](https://cloud.tencent.com/document/product/460/53149) | 0.45 元/千次（月审 ≤300 万次）[[4]](https://cloud.tencent.com/document/product/460/58119) | 2 个月 6000 次全免费；之后 ≈ **13.5 元/月** |

### 推荐接入（免自建网关，腾讯云免费试用）

新版已内置两家官方 SDK 适配器（`backend/app/moderation_adapters.py`），**不需要再自己部署 `CONTENT_MODERATION_API_URL` 网关**，也就不会再出现「网关返回 HTML 导致 JSON 解析失败」的问题：

1. 在 [腾讯云内容安全控制台](https://console.cloud.tencent.com/cms/text/package) 开通「文本内容安全 TMS」，领取新用户 3000 条免费试用包，获取 `SecretId` / `SecretKey`（建议用子账号并只授予 TMS 权限）。
2. 修改 `backend/.env`：

```bash
APP_ENV=production
MODERATION_PROVIDER=tencent_tms
TENCENT_SECRET_ID=你的SecretId
TENCENT_SECRET_KEY=你的SecretKey
TENCENT_TMS_REGION=ap-guangzhou
# TENCENT_TMS_BIZ_TYPE=   # 留空使用默认策略；控制台配置了自定义策略再填
# 清空旧的自建网关变量，避免混淆
CONTENT_MODERATION_API_URL=
CONTENT_MODERATION_API_KEY=
```

3. 重建后端：`docker compose up -d --build --force-recreate backend`，日志应显示 `moderation_professional=True`。

改用阿里云时设 `MODERATION_PROVIDER=aliyun_green` 并填 `ALIBABA_CLOUD_ACCESS_KEY_ID` / `ALIBABA_CLOUD_ACCESS_KEY_SECRET`（RAM 子账号授权 `AliyunYundunGreenWebFullAccess`），默认服务为 `query_security_check`，按所选 Service 核对返回字段。

**诚实说明**：适配器字段依据官方文档实现并用单元测试覆盖了 Pass / Block / Review / 未识别结构的判定逻辑，但当前环境没有真实云账号密钥，**未做真实 API 联调**；首次上线请先用控制台免费额度跑一条测试文案确认返回值。腾讯云 `Review`（需人工复核）与阿里云 `high`/`medium` 均按不通过处理，不会静默放行。

---

## 本地语音识别 TinyASR：让字幕真正对齐配音（免费、可商用、离线）

### 先说明一件事：TinyASR 不是 TTS

[TinyASR](https://github.com/dkaraush/tinyasr) 是 **ASR（语音 → 文字）**，它不会「说话」，
所以**不能替换 `tts.py` 里的配音引擎**（edge-tts / 商业 TTS 网关）。项目里它接在 **TTS 之后**：
听 TTS 合成出来的音频，返回每个词的真实起止时间，用来

1. **字幕逐字对齐**：原先 `script_builder.estimate_word_timestamps` 是按字数等比分配时间戳，
   中文语速不均匀（标点停顿、数字、中英混读）会导致高亮漂移；现在用真实时间轴回填。
2. **配音质检**：100 条/天自动出片时，自动发现「念错/串词/截断/大段静音」这类事故，
   结果写进 `qc.asr`（相似度、告警）。

### 为什么选它

| 维度 | 说明 |
|---|---|
| 费用 | 完全免费、离线推理，无按次计费 |
| 许可 | Apache-2.0（代码与模型），**可商用** |
| 体积 | 中文模型 `zh.tzf` 35.5 MiB（INT4 Zipformer），内存约 120 MiB |
| 速度 | 官方数据约为实时速度的 50~150 倍，一条 60 秒口播远小于 1 秒 |
| 中文精度 | FLEURS CER 10.0 / Common Voice 17 CER 13.1 —— 所以**字幕文字仍取原文，只借它的事件轴**（强制对齐），不用它的错字 |
| 模型来源 | 官方仓库自带 `models/zh.tzf.gz` 与 `silero_vad.onnx.gz`，**不依赖 Hugging Face**，大陆可直接从 GitHub 拉取 |

### 启用步骤

```bash
cd /www/wwwroot/taopupu.mingboai.com/olw/video
# 1. 需要 Rust 工具链（一次性）
curl https://sh.rustup.rs -sSf | sh -s -- -y && source "$HOME/.cargo/env"
# 2. 编译静态库 + 链接 C 薄壳 + 解压中文模型
bash scripts/build_tinyasr.sh
# 3. 依赖 backend/native 目录被挂载进容器（docker-compose.yml 已配好）
docker compose up -d --force-recreate backend
```

成功后新任务的 `qc` 里会出现：

```json
"subtitle_alignment": "asr",
"asr": {"enabled": true, "scenes": 4, "min_similarity": 0.93, "warnings": [], "notes": []}
```

未编译/未找到模型时**不会报错中断出片**，而是如实降级：

```json
"subtitle_alignment": "estimated",
"asr": {"enabled": false, "notes": ["未启用本地语音识别（TinyASR 未编译或未找到模型），字幕时间戳为按字数估算"]}
```

### 如实说明（未验证的部分）

- 官方只发布 Rust 静态库（`rlib` + `staticlib`）+ C 头文件，**没有 CLI、没有 Python 绑定**。
  本仓库新增了 `backend/native/tinyasr_cli.c` 薄壳与 `scripts/build_tinyasr.sh`，
  Python 侧用 ctypes 调用链接出的 `libtinyasr_cli.so`。
- **当前开发环境没有 Rust 工具链，真实推理链路没有跑通过**。已验证的是：
  C 薄壳能对着官方 `include/tinyasr.h` 无警告编译、对齐/质检逻辑有单元测试、
  库缺失时明确降级而不是假装成功。
- 首次部署后请先跑一条 30 秒文案，检查 `qc.asr.min_similarity` 是否在 0.8 以上；
  若明显偏低，多半是 `TINYASR_LANG` 与模型不匹配（中文用 `zh`）。
- 同一套 `transcribe_audio()` 也可用于「拆解爆款视频」：把 `video_extract` 拿到的无水印地址
  用 ffmpeg 抽音轨后转写，得到真实口播文案（当前只取到了视频描述文字，尚未接入，属下一步）。

---

## 常见报错：`can't measure length of multiline text`

**原因**：Pillow 的 `ImageDraw.textlength()`（内部 `FreeTypeFont.getlength()`）只要文本里含 `\n` 就直接抛
`ValueError: can't measure length of multiline text`。卡片标题、图解元素、字幕条都是单行排版，
用户文案如果是多行的（一行一句、句末不带标点，或从别处粘贴带换行），换行符会一路带进渲染环节，
整条任务失败。

**已在代码里修掉（三层防线，任意一层单独都能挡住）**：

1. **入口清洗**：`POST /api/generate`、`/api/generate/batch`、`batch_factory` 的提示词字段、`pipeline.run_task`
   拿到文案即调 `text_layout.sanitize_text()`：`\r \n \t \v \f`、C0（`\x00-\x1f`）、DEL、C1（`\x80-\x9f`，含 NEL `\x85`）、
   U+2028/U+2029、零宽字符（U+200B–U+200D、U+FEFF）全部压成空格并合并连续空白 —— 脏字符不入库；
   `script_builder.split_into_scenes()` 仍把句号/问号/换行当句子边界做分镜；
2. **测量兜底**：`renderer.py` / `hyperframes_renderer.py` 的所有文本测量走 `text_layout.measure_width()`，
   多行按最长行取宽，并且 `except Exception` 按字符数估宽兜底，绝不把 Pillow 的 `ValueError` 抛给上层；
3. **绘制前压平**：所有 `draw.text` 的文本参数都过 `text_layout.safe_text()`（单行排版元素强制 `single_line`）。

顺带修掉：图解风英文字体写死 `/usr/share/fonts/liberation-sans/...`（Debian 实际路径是 `truetype/liberation/`，
带英文副字幕会 `OSError`）。

**中文字体怎么来（三选一）**：① 生产镜像已 `apt-get install fonts-noto-cjk`；② `export CJK_FONT_PATH=/path/to/font.ttf`；
③ `cd backend && python scripts/fetch_cjk_font.py` 下载 Noto Sans SC 到 `backend/assets/fonts/`（**不入库**，`.gitignore` 已忽略）。
自检命令：`docker compose exec backend python -c "from app import renderer; p=renderer._resolve_font_path(); print(p, renderer.font_renders_cjk(p))"`，
第二项必须是 `True`。

> **更正（重要）**：上一轮我在这里写过"仓库自带 `NotoSansCJK-Bold.ttc` 作为兜底"。那个文件其实是只有 6,253 个
> 拉丁/IPA 字形的字体（名称误导），能加载、能测宽、能画方块，但**画不出中文**——真实出片时中文全是 □□□。
> 文件已删除；现在 `renderer.font_renders_cjk()` 会把"汉字与 U+E000 渲染结果相同"的字体判定为豆腐块，
> `tests/test_font_resolution.py` 用它守住，DejaVu 这类字体再也无法冒充中文字体。

**部署更新**：`git pull` 后 `docker compose up -d --build --force-recreate backend`。

**回归测试**（防止新元素再踩）：

- `backend/tests/test_multiline_regression.py`：把 `ImageDraw.textlength` / `ImageDraw.text` 换成探针（收到含换行/控制字符
  的文本立即失败），再把全部风格 + 图解风每类元素用一份脏文案全量渲染；另有 API 入口测试断言库里存的文案不含 `\n`。
- `backend/tests/test_font_resolution.py`：自带字体存在、可测量可绘制、解析优先级与缺失时的报错文案。
- `backend/tests/test_text_layout.py`：早期单元用例（保留，覆盖 `single_line` / `split_lines` 语义）。

---

## 生成的视频没有声音？免费 TTS 方案与排查路径

### 根因（最可能）

项目原先锁定 `edge-tts==6.1.12`（2024 年版本）。微软在 2026 年把语音接口鉴权升级为
**`Sec-MS-GEC v2` token**（见 edge-tts 7.3.0 / 7.4.x 更新日志），旧客户端拿不到音频，
于是整条配音链失败、静默降级成「静音占位」——视频就变成没声音。
旧代码还把异常 `except: pass` 吞掉了，所以你只看到没声音、看不到原因。

### 本次改动

1. **升级 `edge-tts` 到 7.4.3**（requirements.txt），支持新鉴权 + 自动重试 + 代理；
2. **不再吞异常**：每一次失败的真实原因都会带到任务结果 `qc.tts.error` / `qc.tts.attempts`，
   前端在「没有声音」的视频下面直接显示原因；
3. **新增离线兜底渠道 Piper**（MIT、免费、不需要外网），链接顺序：
   商业网关 → edge-tts → Piper → 静音占位；
4. **新增诊断接口**：`GET /api/tts/status`（能力探测）、`POST /api/tts/test`（真跑一次合成）；
5. **`TTS_REQUIRE_REAL=1`**：所有真实渠道都失败时让任务失败并退额度，而不是产出一个没声音的视频。

### 免费 TTS 方案对比

| 方案 | 费用 | 需外网 | 质量 | 说明 |
|---|---|---|---|---|
| **edge-tts 7.4.x** | 完全免费 | 是（微软服务，大陆不稳定） | 很好（微软神经网络音色） | 默认渠道；升级后大概率直接恢复声音 |
| **Piper**（本项目已内置） | 完全免费、MIT 可商用 | **否**，纯本地 CPU | 中等（清晰但偏机械） | 中文模型 `zh_CN-huayan-medium`，约 60MB；适合做兜底 |
| 阿里云百炼 / 火山引擎 TTS | 有免费额度，超出按字符计费 | 是（国内节点快） | 很好 | 配 `TTS_API_URL`/`TTS_API_KEY`，最稳的商业方案 |
| Kokoro / MeloTTS | 免费（模型需下载） | 否 | 中上 | 中文支持不如 Piper 成熟，未接入 |

### 立即排查三步

```bash
cd /www/wwwroot/taopupu.mingboai.com/olw/video
# 1. 重建后端（拿到 edge-tts 7.4.3）
docker compose up -d --build --force-recreate backend
# 2. 看能力状态
curl -s http://127.0.0.1:8000/api/tts/status | python3 -m json.tool
# 3. 真跑一次合成（需要登录 token，或用容器内直连）
docker compose exec backend python -c "
import asyncio, tempfile, os
from app import tts
d = tempfile.mkdtemp(); p = os.path.join(d,'t.mp3')
r = asyncio.run(tts.synthesize_speech('这是一段配音测试。', p))
print(r['provider'], r['is_real_tts'], r.get('tts_error'))
print('attempts:', r.get('attempts'))
"
```

返回里 `provider=edge_tts / is_real_tts=True` 就说明声音回来了。

### 如果 edge-tts 仍然不通（大陆机房常见）

启用完全离线的 Piper（一次性操作）：

```bash
# 1. 装 piper-tts 进镜像
INSTALL_PIPER=1 docker compose build backend && docker compose up -d backend
# 2. 下载中文语音模型（走 hf-mirror 镜像，约 60MB）
bash scripts/download_piper_voice.sh
# 3. backend/.env
#    TTS_PROVIDER=auto        # 或 piper（强制只用离线）
#    PIPER_VOICE=zh_CN-huayan-medium
#    TTS_REQUIRE_REAL=1
docker compose up -d --force-recreate backend
```

**如实说明**：Piper 分支按 `piper-tts==1.9.3` 的公开 API 实现，但开发环境无法访问 Hugging Face，
**没有下载中文模型做过真实合成验证**；未安装/缺模型时会记录原因并继续降级，不会假装成功。
部署后请用上面的第 3 步实测一次。若提示中文音素化缺 `g2pw` 资源，按 piper-tts 文档补齐后再试。

---

## 运营管理端（独立 Python 后台，服务端渲染）

### 是什么

`backend/app/admin_console.py`：一个独立的 FastAPI 子应用，挂在后端 `/admin` 下，
**纯 Python 服务端渲染 HTML**（没有 Node 构建、不参与前端打包），视觉沿用用户端的深色 + 琥珀色主题。
前端只加了一层透明反向代理 `frontend/app/admin/[[...path]]/route.ts`，让你用主域名就能进。

### 怎么进

1. 服务器 `backend/.env` 配置管理员邮箱（逗号分隔），然后重建后端：

```bash
ADMIN_EMAILS=admin@yourdomain.com
docker compose up -d --build --force-recreate backend
```

2. 用该邮箱在**用户端先注册一个账号**（密码 ≥6 位）：用户端首页登录/注册，或

```bash
curl -X POST http://127.0.0.1:8000/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@yourdomain.com","password":"你的密码"}'
```

3. 浏览器打开：`https://你的域名/admin/`（经前端代理）或 `http://服务器IP:8000/admin/`（直连后端）

### 包含哪些页面

| 页面 | 路径 | 能做什么 |
|---|---|---|
| 概览 | `/admin/dashboard` | 用户数/生成数/今日生成/失败数/订单/收入 卡片、近 7 天生成量柱状、最近任务与订单、配音与审核状态 |
| 用户 | `/admin/users` | 邮箱搜索、分页、**人工补/扣额度**（客服补偿） |
| 订单 | `/admin/orders` | 按 status 筛选（pending/paid/failed）、金额与渠道 |
| 任务 | `/admin/tasks` | 按状态筛选，直接看到失败原因和本次用的配音渠道 |
| 兑换码 | `/admin/redeem` | 批量生成兑换码（额度/次数/前缀），查看已用次数 |
| 系统状态 | `/admin/system` | TTS 各渠道与版本、Piper 模型是否就位、审核渠道、APP_ENV、管理员白名单 |

### 权限与安全（如实说明）

- 鉴权沿用项目现有最小实现：**邮箱在 `ADMIN_EMAILS` 里就是管理员**，没有 RBAC、没有操作审计表；
- 登录态是 HMAC 令牌放在 **HttpOnly + SameSite=Lax** Cookie 里，7 天过期；
- 表单采用「POST → 303 重定向」，SameSite=Lax 能挡住跨站表单提交，但**没有独立 CSRF token**；
- 人工调整额度只打印在容器日志里（`[admin] 调整额度 by=...`），要追责请补 `admin_actions` 审计表；
- 建议在 nginx 上再叠一层限制，例如只允许办公网访问：

```nginx
location /admin/ {
    allow 203.0.113.0/24;   # 你的办公网
    deny all;
    proxy_pass http://127.0.0.1:3000;   # 前端代理；如需直连后端改成 8000
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

### 新增/改动的代码

- `backend/app/admin_console.py`：整个管理端（路由、页面、样式、鉴权）
- `backend/app/db.py`：新增 `admin_list_users / admin_list_orders / admin_list_tasks /
  admin_list_redemption_codes / admin_adjust_credits / admin_daily_series`
- `backend/app/main.py`：`admin_console.mount(app)` 挂载到 `/admin`
- `frontend/app/admin/[[...path]]/route.ts`：同域反向代理（转发 Cookie 与表单）
- `backend/tests/test_admin_console.py`：14 项测试（未登录跳转、非白名单拒绝、伪造 Cookie、
  写操作必须登录、额度不为负、兑换码生成、XSS 转义、退出登录）

---

## 运营管理端：CSV 导出 / 退款补单 / 任务重跑删除 / 用户封禁 / 渠道统计

在原有管理端（概览/用户/订单/任务/兑换码/系统状态）之上补齐的五个运营能力，全部有单测覆盖（`backend/tests/test_admin_ops.py`，14 项）。

### 1. CSV 导出

| 入口 | 内容 |
|---|---|
| `/admin/export/users.csv?q=` | 邮箱、用户ID、额度、状态、注册时间 |
| `/admin/export/orders.csv?status=` | 订单号、用户、套餐、金额、额度、状态、渠道、创建/支付时间 |
| `/admin/export/tasks.csv?status=` | 任务、用户、风格、模式、状态、配音渠道、是否真实配音、错误 |
| `/admin/export/codes.csv` | 兑换码、额度、已用/上限、过期、创建时间 |
| `/admin/export/channels.csv?days=` | 渠道与套餐维度：订单数/已支付/待支付/退款/收入 |

页面右上角都有「导出 CSV」链接，导出内容跟随当前筛选条件。全部带 **UTF-8 BOM**，Excel 双击不乱码；文件名通过 `Content-Disposition` 触发下载。

### 2. 订单退款 / 补单

- **补单**（`pending`）：用户线下付款但支付回调没到账时，运营手动标记已支付 → `status=paid`、`provider=manual`、写入 `paid_at` 与备注，并**加额度**。与真实回调共用 `WHERE status='pending'` 的原子更新，**重复点击不会重复加额度**。
- **退款**（`paid`）：`status=refunded`、记录 `refunded_at`，并**扣回当初赠送的额度**（按用户当前余额为上限，**绝不会扣成负数**），扣回数量存进 `refund_credits_deducted`。`pending`/已退款订单不能重复退。

### 3. 任务重跑 / 删除

- **重跑**：用原任务的文案、风格、模式新建一条任务并异步执行，**不扣用户额度**；关键点是 `run_pipeline` 的 `user_id` 传 `None`，否则失败时会触发退款，反而凭空给用户加额度（有专门的测试守着这一条）。原任务保留，新任务独立记录。
- **删除**：同时删除 `task_states` 与 `generation_tasks` 记录，并删掉对应视频文件（`video_path` 若指向目录则整目录删除）。

### 4. 用户封禁

- 用户页有「封禁/解封」按钮；封禁后 `users.banned=1`。
- 立即生效：`get_current_user` 对**已签发的令牌**也返回 403，`/api/auth/login` 同样拒绝，管理端登录也会提示「账号已被封禁」。
- **管理员账号不能被封禁**（路由里显式拦截），避免把自己或同事锁在门外。

### 5. 渠道统计

`/admin/channels?days=7|30|90|365`：按 **支付渠道**（alipay / mock / manual）和 **套餐**（pkg_trial…pkg_studio）两个维度聚合订单数、已支付、待支付、退款数、收入。收入只统计 `status=paid`，退款单独计数不计入收入。

### 6. 附带：操作审计表（之前缺的那一环）

所有写操作都会写进新表 `admin_actions`（管理员邮箱、动作、对象、详情、时间），在「系统状态」页展示最近 20 条：

```
ban_user / unban_user / refund_order / mark_order_paid / rerun_task / delete_task / adjust_credits
```

### 数据库迁移（自动）

`db.init_db()` 启动时按需补列，无需手工迁移：

- `users.banned INTEGER DEFAULT 0`
- `orders.refunded_at REAL`、`orders.admin_note TEXT`、`orders.refund_credits_deducted INTEGER DEFAULT 0`
- 新表 `admin_actions`

### 仍未做的（明确边界）

- 没有回滚入口（退款不可撤销，需要人工补单冲正）
- 重跑任务不受每日队列上限约束（运营操作，风险自担）
- 仍是邮箱白名单鉴权，没有 RBAC 与登录二次验证

---

## 积分规则与用户积分设置

### 1. 用户积分怎么设

管理端「用户」页每行有两个表单：

- **增减**：填 `10` 就是 +10，填 `-5` 就是 -5（对应 `POST /admin/users/{id}/credits`）
- **设为**：直接把余额改成填写的数字（对应 `POST /admin/users/{id}/credits/set`），用于发放/纠错

两者都不会把余额改成负数，操作全部写入 `admin_actions` 审计表。

### 2. 每条视频扣多少积分：可配置规则

管理端「积分规则」页（`/admin/credits`）：

| 层级 | 键 | 优先级 | 说明 |
|---|---|---|---|
| 全局默认 | `credit.default` | 最低 | 未单独配置时使用，出厂值 1，也可用环境变量 `CREDIT_COST_DEFAULT` 改初值 |
| 按风格 | `credit.style.<style_id>` | 中 | 例如「卡片口播风」设 5，其他风格仍按默认 |
| 按创作模式 | `credit.mode.<mode_id>` | 最高 | 例如「数字人口播」成本高，设 8 |

生效公式：**模式单价 > 风格单价 > 全局默认**；取值范围夹在 0~1000，`0` 表示该风格免费。
规则存在 SQLite 的 `app_settings` 表，**保存即刻生效，不需要重启服务**，也不会被容器重建覆盖（`storage` 是持久卷）。

### 3. 扣费与退款的一致性

- 单条生成：`POST /api/generate` 按实际单价扣减，返回 `credits_used`；
- 批量生成：按「条数 × 单价」一次性扣减，余额不足返回 402 并说明总需多少；
- **任务失败退款按实际单价退**（`run_pipeline(..., credits_used=N)`），不会出现"扣 5 退 1"让用户白亏；
- 积分不足的报错会带上具体数字，例如：
  `{"detail":"生成额度不足：该风格每条需要 5 积分，请充值后再试"}`

### 4. 前端展示

- `/api/styles` 现在每个风格带 `credits` 字段，用户端风格卡片上直接显示「X 积分/条」（`StyleSelector.tsx`）；
- `/api/system/status` 暴露完整 `credit_rules`，便于排查"为什么扣了 5 分"。

### 5. 实测结果（沙盒）

| 场景 | 结果 |
|---|---|
| 默认价改 3、card_host 改 5 | `/api/styles` 返回 card_host=5、其他=3 ✓ |
| 余额 12 用 card_host 生成 | `credits_used=5`，余额 12→7 ✓ |
| 余额 2 用 card_host 生成 | 402「每条需要 5 积分」✓ |
| 余额 2 用 big_text_flash(3) 生成 | 402「每条需要 3 积分」✓ |
| 任务渲染失败 | 按 5 分退还（余额回到 12）✓ |
| 管理端「设为」余额 | 12 → 42 精确生效 + 审计留痕 ✓ |

> 沙盒没有 FFmpeg（系统 CJK 字体问题已由仓库自带字体兜底解决），正好验证了"失败按实际单价退款"这条链路。

**边界**：积分规则只决定扣多少，不反映真实成本；重跑任务（管理端）不扣积分；退款/补单是订单维度，与积分规则相互独立。

## 按真实成本定价（动态定价，第 16 轮）

固定单价的问题很简单：**30 秒口播和 5 分钟图解扣一样多积分**，长视频亏、短视频多收。
这一轮把扣费改成「先算这次真实花了多少钱，再按倍率换成积分」。

### 1. 定价口径（管理端「成本定价」页可改，改完即生效）

| 项目 | 配置键 | 出厂值 | 说明 |
|---|---|---|---|
| 计费模式 | `pricing.mode` | `dynamic` | `dynamic`=按实测成本；`credit`=旧的固定单价（回滚用） |
| 机时 | `price.machine_hour_yuan` | 0.8 元/小时 | 渲染/剪辑/合成，按任务墙钟时间折算 |
| 配音 | `price.tts_1k_chars_yuan` | 2 元/千字 | 按真正送去 TTS 的字数；静音回退记 0 字 |
| 存储 | `price.storage_gb_month_yuan` × `price.storage_months` | 0.12 元/GB·月 × 1 月 | 成片+源片，按保留期折算一次 |
| 出网 | `price.traffic_gb_yuan` | 0.5 元/GB | 按成片体积估 |
| 售价倍率 | `price.multiplier` | 5 | 售价 = 成本 × N |
| 积分汇率 | `price.yuan_per_credit` | 1.0 元 | 1 积分值多少人民币 |
| 单条上下限 | `price.min_credits` / `price.max_credits` | 1 / 200 | 防止 0 元单与"估错扣穿" |

> 这组数字是产品负责人给的（2026-12-31），**不是从云厂商报价单核出来的**；换供应商/换机型要自己复核。
> 全部存在 `app_settings`，容器重建不会丢。

公式：`积分 = ceil(实测成本 × 倍率 ÷ 每积分汇率)`，再夹到 `[min, max]`。分项都保留到 4 位小数写进账单。

### 2. 两个阶段：预扣 + 结算（这条最容易出事故）

提交时还不知道真实耗时，所以：

1. **预扣**（提交接口）：按字数（4.5 字/秒）或源片时长的估算先扣，响应里 `credits_estimated=true` + `pricing` 明细；
2. **结算**（任务跑完）：按实测机时/字数/体积重算，**多扣的退回、少扣的补扣**，写进 `task_states.usage.settlement`，
   用户端 `GET /api/tasks/{id}` 的 `billing` 字段就是这张账单；
3. **补扣不允许把余额扣成负数**：余额不够就扣到 0，差额记 `surcharge_unpaid` 并在账单里说明；
4. **结算幂等**：同一任务重复结算（worker 重试、管理端重跑）直接返回旧账单，不会重复退钱；
5. **失败任务**仍然全额退回预扣（与改造前一致，不因为改成动态定价就少退）。

估算比例（`price.estimate_render_ratio` / `price.estimate_edit_ratio`）是校准项：管理端「实测对账」会显示
`实测机时 ÷ 成片时长` 的中位数，和配置值差得远就改它。
**注意这个中位数只统计「真实配音成功」的样本**：TTS 失败重试会白等几十秒，把墙钟机时抬高十几倍
（沙盒里出现过 7.5 倍 vs 配置 1.6 的假信号），拿那种样本校准只会把估算带偏，所以样本不足时显示 `—`。

### 3. 前端怎么让用户不懵

- `POST /api/pricing/quote`（需登录）：文案边写边试算，**只回积分，不回单价和成本**（毛利数据不给用户端）；
- 「生成视频 · 预计 N 次额度」+ 说明「跑完按实测用量多退少补；失败全额退回」；
- 任务卡片上直接展示「预扣 6 → 实际 1（已退 5）· 实测成本 ¥0.04」。

### 4. 回滚

管理端「成本定价」→ 计费模式切到 `固定单价（回滚用）`，等价于第 15 轮之前的行为：
`credit_rules` 的模式/风格/默认单价照旧生效，不估算、不结算。也可以直接写库：

```bash
sqlite3 storage/app.db "INSERT INTO app_settings(key,value,updated_at) VALUES('pricing.mode','credit',strftime('%s','now')) ON CONFLICT(key) DO UPDATE SET value='credit';"
```

### 5. 对账看哪里

| 想知道什么 | 看哪里 |
|---|---|
| 这条任务为什么扣这么多 | `GET /api/tasks/{id}` → `billing.usage`（机时/字数/体积分项） |
| 动态定价有没有赚 | 管理端「成本定价」页「实测对账」表：平均成本 vs 平均积分 |
| 估算准不准 | 同上页「实测机时 ÷ 成片时长」对比配置值 |
| 谁改过价格 | `admin_actions` 表（`set_pricing_mode` / `set_prices`） |

### 6. 实测结果（沙盒，真实 HTTP + 真实流水线）

| 场景 | 预扣 | 结算 | 实测成本 | 机时 |
|---|---|---|---|---|
| 71 字文案（沙盒无 TTS → 静音回退） | 1 积分 | 1 积分（无差额） | ¥0.0305 | 135.0 秒 |
| 12 秒口播一键剪辑（临时把估算比例调到 300，制造"预扣 > 实扣"） | 5 积分 | **1 积分，退 4** | ¥0.0007 | 2.4 秒 |
| 同一任务重复结算（模拟 worker 重试） | — | **只退一次**（修复前会退两次） | — | — |

第一条同时验证了「静音回退 → 报文字数记 0」：这笔钱只收了机时，没按 71 字去收配音费。
第二条是为了在没有真实 TTS 的环境里验证**多退路径**：把估算比例临时调高，预扣 5 → 实扣 1 → 余额 68→72，
跑完立刻恢复了配置（审计表里有记录）。

> 顺带一个真实的规模感：这条 12 秒口播实测成本 ¥0.0007，但 `min_credits=1` 兜住了 1 积分下限，
> 也就是短视频靠下限兜、长视频才逐步贴近真实成本 —— 这个"下限"要不要留，是产品定价决策，不是技术问题。

### 7. 如实说明（未验证/有偏差的部分）

- **机时按墙钟时间**：同一台机器并发跑多个任务时会低估真实 CPU 成本，多 worker 部署要按副本数上调机时单价；
  另外墙钟时间**包含等待外部 TTS 的时间**（那段时间机器其实是空闲的），若 TTS 是外部 API、等待明显，
  机时单价应适当下调，或后续把 TTS 等待单独剔出（这轮没做）；
- **存储只折算一次**（默认 1 个月保留期），不是真按月扣；改 `HISTORY_RETENTION_DAYS` 或源片过期策略后要同步 `storage_months`；
- **沙盒没有真实 TTS**（外网受限，edge-tts 走静音回退），所以「按字数计费」这条路径只有单元测试覆盖，
  实机验证到的是「静音回退 → 字数记 0 → 只收机时」以及「预扣 6 → 实扣 1 → 退 5」的退款链路；
- 出网成本按成片体积估，没有真实 CDN 计费对账。

## 对话规则与兑换码规则

两块规则都在运营管理端可视化配置，存 SQLite `app_settings`，**保存即生效、无需重启**，改动全部写入 `admin_actions` 审计。

### 1. 对话规则 `/admin/dialog`

约束「AI 生成口播文案」时的话术规范：

| 配置项 | 作用 | 默认 |
|---|---|---|
| `dialog.tone` | 语气（professional / friendly / passionate / plain） | professional |
| `dialog.platform` | 平台约束（douyin / channels / xiaohongshu / generic） | generic |
| `dialog.max_chars` | 单条字数上限，超出按标点截断 | 600（=系统原上限，即默认不额外收紧） |
| `dialog.cta` | 结尾行动号召，缺失时自动补齐 | 空 |
| `dialog.banned_phrases` | 表述规范词（逗号分隔），命中**只提示不删改** | 空 |
| `dialog.extra_instructions` | 附加要求，原样拼进 prompt | 空 |

生效位置：

- `batch_factory.generate_scripts` 的 LLM 引擎：`build_prompt_suffix()` 拼在上述 prompt 末尾；
- 两个引擎的结果都过一遍 `apply_to_script()`：超长截断（尽量在标点处切）、补 CTA（先清理句尾逗号避免「，。点我领取」）、命中表述词写入提示；
- `POST /api/scripts/generate` 返回新增 `rule_issues: list[str]`，用户端文案区展示前 8 条并提示人工确认。

> **红线（AGENT_RULES 规则三）**：`banned_phrases` 是业务话术规范（广告法极限词、竞品名），**不替代内容安全审核**，
> 也不允许被当成"敏感词库"来关闭专业审核开关。内容安全仍由 `content_moderation.py` 走阿里云/腾讯云判定。
> 页面上明确写了这一段边界说明。

### 2. 兑换码规则 `/admin/redeem`

| 配置项 | 作用 | 默认 / 范围 |
|---|---|---|
| `redeem.default_credits` | 新码默认额度 | 50（1~100000） |
| `redeem.default_max_uses` | 新码默认可用次数 | 1（1~10000） |
| `redeem.default_valid_days` | 新码默认有效天数，0=长期 | 0（0~3650） |
| `redeem.code_prefix` | 码前缀（只留字母数字，大写） | 空 |
| `redeem.code_length` | 随机段长度 | 8（6~16） |
| `redeem.per_user_limit` | 每人最多兑换几个码，0=不限 | 0（0~1000） |

- 生成表单留空/传 0 时用规则默认值；`valid_days=-1` 表示用默认天数，`0` 表示长期有效；
- 兑换校验顺序：码存在 → 未过期 → 未达使用上限 → 同一用户未用过该码（DB 唯一约束）→ 用户累计兑换数未超上限；
  任一失败直接 400 + 可读原因，**不会出现扣一半的中间状态**；
- 新增 `GET /api/redeem/rules`（公开）返回 `per_user_limit` 与提示文案，用户端充值面板展示；
- 兑换码页新增「兑换记录」区块（码 / 用户 / 额度 / 时间），排查纠纷用。

**边界**：规则只作用于**新建的码**和**兑换时的账号上限**，不会追溯修改已发出的码；已发出的码额度/有效期以生成时为准。

## 稳定性与安全加固（卡死任务 / 限速 / 成片签名）

### 1. 卡死任务自愈（避免"所有人 429 + 用户额度不退"）

渲染进程被杀死、容器重启、开发热重载都会让 `task_states` 残留 `pending/running` 行。
旧逻辑下这些行永久计入 `active_task_count()`，导致**队列一直满**、新任务全部 429，且已扣积分不退。

- 渲染期间 `pipeline._heartbeat()` 每 60 秒刷新一次 `task_states.updated_at`；
- `db.active_task_count()` 只统计**心跳未超时**的任务；
- `db.reap_stale_tasks()` 把超时任务标记 `failed`（原因："任务超时未完成…已自动清理并退还额度"）并**按 `generation_tasks.credits_used` 退款**（管理端重跑的任务为 0，不会误退）；
- 触发时机：进程启动、每次 `/api/generate` 与 `/api/generate/batch` 提交前、管理端「系统状态 → 清理卡死任务并退款」（写审计 `reap_stale_tasks`）。

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `TASK_STALE_SECONDS` | 1800 | 多久无心跳算卡死，最小 120 |

> 正常慢任务因为有心跳不会被误杀；判定与退款都带 `updated_at` 条件，重复执行不会重复退款。

### 2. 登录 / 兑换限速（`app/security.py`）

| 端点 | 阈值（默认） | 锁定 | 环境变量 |
|---|---|---|---|
| `POST /api/auth/login` | 10 分钟内失败 5 次 | 10 分钟（429 + `Retry-After`） | `LOGIN_MAX_ATTEMPTS` / `LOGIN_WINDOW_SECONDS` / `LOGIN_LOCKOUT_SECONDS` |
| `POST /admin/login` | 同上 | 同上（表单页就地提示） | 同上 |
| `POST /api/redeem` | 10 分钟内"码不存在" 10 次 | 10 分钟 | `REDEEM_MAX_ATTEMPTS` / `REDEEM_WINDOW_SECONDS` / `REDEEM_LOCKOUT_SECONDS` |

- 只在失败时计数，登录/兑换成功后清零；锁定键是 `邮箱 + 客户端 IP`（取 `X-Forwarded-For` 首段）。
- **如实说明**：计数在进程内存里，多 worker / 多机各算各的、重启清零。要抗分布式撞库请再上前置 WAF/网关限速或 Redis。

### 3. 成片访问鉴权（`app/media_auth.py`）

- `GET /api/tasks/{task_id}` 现在**必须登录**，且 `generation_tasks.user_id` 必须等于当前用户（`ADMIN_EMAILS` 白名单可查全部）；越权统一返回 `404 任务不存在`，不泄露任务是否存在。
- `/storage/*` 由 `SignedStaticFiles` 接管：必须带 `?sig=<exp>.<hmac>`，签名为 HMAC-SHA256(`APP_SECRET_KEY`, `路径:过期时间`)，**绑定路径**，拿到 A 的签名也读不了 B；
- 有效期默认 6 小时（`MEDIA_SIGN_TTL_SECONDS`），过期后重新请求 `/api/tasks/{id}` 或 `/api/history` 换新链接；
- 无签名 / 伪造 / 过期一律 `403 {"detail":"链接无效或已过期…"}`；
- 页面里 `<video>` 直接用签名 URL 播放，Range 请求不受影响（仍走 StaticFiles）。

> **边界**：这是"时效链接"级保护，不是 DRM——拿到链接的人在过期前仍能分享/下载。
> 按人鉴权、防盗链请接 CDN 签名或对象存储私有桶 + STS 临时凭证。
> 另外：管理端表单目前**没有 CSRF token**（依赖 SameSite=Lax Cookie + 仅内网/白名单使用），
> 若要把后台暴露到公网，建议补 CSRF token 或用反向代理做 mTLS/IP 白名单。

## 管理端 CSRF 与单用户队列配额

### 1. CSRF 防护（`app/csrf.py`）

- 任意 GET 页面响应时下发 `admin_csrf` Cookie（HttpOnly + SameSite=Lax），并把同名 token 注入页面里**所有** `<form method="post">` 的隐藏字段（`csrf`）；
- 所有写请求（登录、退出、积分、兑换码、对话规则、封禁、退款、重跑、删除…）都要校验「表单 token == Cookie token」，不一致返回 `403` 且**不执行任何写操作**；
- 也支持 `X-CSRF-Token` 请求头，方便脚本化调用；
- 表单过期时刷新页面即可拿到新 token，不会卡死。

**部署注意**：如果后台挂在自建反向代理后，请确保代理**透传全部 `Set-Cookie` 响应头**（项目自带的 Next 代理已改为 `getSetCookie()` 全量透传）。
私钥沿用 `APP_SECRET_KEY`，生产环境必须换成真实随机值（启动检查会拒绝占位符）。

### 2. 单用户队列配额

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `MAX_ACTIVE_TASKS_PER_USER` | 10 | 单个账号同时排队/渲染的任务上限（含批量提交的条数），最小 1 |

- 校验顺序：卡死任务自愈 → 全局队列上限（`MAX_QUEUED_TASKS`）→ **单用户配额**；
- 超限返回 429，信息形如「你同时排队的任务已达上限（10 条，每个账号独立计算）。当前可再提交 3 条…」；
- 只统计**有心跳**的任务，卡死任务既不影响全局队列也不占用个人配额；
- `/api/system/status` 暴露 `max_active_tasks_per_user` 便于排查。

> **建议**：商用多租户可把配额做成按套餐/租户配置（当前是全局环境变量），并把限速/配额放到网关层统一做。

## 安全加固二期（响应头 / RBAC / 2FA / 分级配额 / 视频删除 / 主题）

### 1. 安全响应头（`app/security_headers.py`）

| 头 | 后台 `/admin` | 用户端 API `/api`、`/storage` | 前端 Next.js |
|---|---|---|---|
| `X-Frame-Options` | `SAMEORIGIN` | `SAMEORIGIN` | `SAMEORIGIN` |
| `Content-Security-Policy` | `default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'self'` | `default-src 'none'; frame-ancestors 'self'; base-uri 'none'` | 未设置（Next 需要 inline/eval，写错会整体打挂） |
| `X-Content-Type-Options` / `Referrer-Policy` / `Permissions-Policy` | ✅ | ✅ | ✅ |

> 用 `SAMEORIGIN` 而不是 `DENY`：跨站 iframe 会被拒（点击劫持的真实场景），同时不挡站内嵌预览。

### 2. RBAC 角色

```bash
ADMIN_ROLES="boss@x.com:owner,cs@x.com:ops,intern@x.com:viewer"
```

| 角色 | 权限 |
|---|---|
| `owner`（未配置时的默认） | 全部 |
| `ops` | 查看全部 + 常规写（积分/兑换码/对话规则、补单、清理卡死任务、配额）；**不能**退款、删除、封禁、重跑、改用户余额 |
| `viewer` | 只读，任何写操作 403 |

判定实现是**路径前缀级**（`rbac.OWNER_ONLY_MARKERS`），不是资源级 RBAC；要更细的权限请接 Casbin / 企业 SSO。

### 3. 两步验证（TOTP，`app/totp.py`）

- 后台「安全 → 生成密钥并开始绑定」→ 把密钥/otpauth URI 加进验证器 → 输入 6 位码确认；
- 绑定后登录必须填动态码（±30 秒容错）；密钥存 `app_settings` 的 `admin_totp.<email>`；
- `ADMIN_2FA_REQUIRED=1`：未绑定 2FA 的管理员登录后只能待在「安全设置」页，避免把自己锁死；
- 密钥丢失用服务器上执行 `python -m app.totp show|reset|verify <email>` 处理。

> 边界：软件令牌级，不防中间人钓鱼（需要 WebAuthn/硬件密钥）；没有恢复码。

### 4. 分级并发配额（`app/quota_rules.py` + `/admin/quota`）

优先级：**用户特效 `quota.user.<id>` > 套餐 `quota.package.<package_id>`（取最近一笔已支付订单）> 默认 `quota.default`**，范围 1~200。

- 超限返回 429：「你同时排队的任务已达上限（N 条，每个账号独立计算）。当前可再提交 M 条…」；
- 只统计有心跳的任务，卡死任务不占配额；
- `/api/system/status` 暴露 `quota_rules`；所有修改写 `admin_actions`。

### 5. 用户删除自己的视频

`DELETE /api/tasks/{task_id}`：需登录 + 归属校验；`pending/running` 不允许删除；删除数据库记录 + 整条任务目录（成片/配音/中间产物）；**不退还额度**（额度在生成成功时已消耗）。
用户端历史记录每条带「删除」按钮，二次确认后调用。

### 6. 用户端背景色主题

- 五套预设：墨黑（默认）/ 石墨 / 午夜蓝 / 深林绿 + **羊皮色**（浅色），只覆盖 CSS 变量；
- **羊皮色（parchment）**：`--bg #f4e9d3 / --card #fbf4e3` 暖纸底 + `--text #2a2216` 深墨字（对比度 13:1）；
  金色压深为 `--accent #c9961f`（金底配深墨字 6.3:1）、链接 `--accent-2 #8a5f08`（浅底 4.7:1），并切 `color-scheme: light`；
- 为了让浅色主题不"脏"，把原先硬编码的颜色统一收进变量：`--input-bg`（输入框/分段控件）、`--danger/-danger-ink`、`--teal/-teal-ink`、`--script-ink`、`--pill-bg/-pill-border`、`--accent-2`、`--accent-gradient`、`--backdrop`、`--shadow`；组件里已无写死的深色值；
- 关键文字对比度自检：正文 13.0:1、次要 5.4:1、链接 4.7:1、主按钮 6.3:1、危险色 5.4:1（均 ≥ WCAG AA 4.5:1）；
- 选择写 `localStorage["video-theme"]`，`app/layout.tsx` 的首屏脚本在 hydration 前恢复，避免闪一下默认色；
- 运营后台（Python 服务端渲染）仍固定深色 + 琥珀色，不跟随用户端主题：它是运营内部界面，配色按「跟用户端深色版一致」的约定执行。

### 7. 限速接 Redis

```bash
REDIS_URL=redis://127.0.0.1:6379/0
```

- 配置后登录/兑换限速改用 Redis 计数（`INCR` + `EXPIRE` + `TTL`），多 worker / 多机共享；
- 需要 `pip install redis`；未安装或连不上时打印日志并**回退进程内存**，不会拒绝正常请求；
- 说明：沙盒环境没有 Redis，Redis 后端只用假客户端做了单测，**未在真实 Redis 上验证**。

## 代码质量护栏（CI / lint / 依赖锁定）

这一节讲的是"怎么防止改坏"，部署时不需要额外操作，但**开发与合并 PR 时必须过**。

### CI 跑什么（`.github/workflows/ci.yml`）

| 任务 | 内容 | 失败含义 |
|---|---|---|
| 后端 · lint | `ruff check app tests` | 有未定义名/未用导入/语法级问题、导入顺序乱 |
| 后端 · 语法 | `python -m compileall -q app tests` | 有文件编译不过（语法错误、缩进错） |
| 后端 · 单测 | `python -m unittest discover -s tests` | 行为回归（当前 **196** 例） |
| 前端 · 类型 | `npx tsc --noEmit` | 类型不匹配 |

刻意**不跑** `next build` 和真渲染：前者与 `tsc` 高度重叠且要 2~3 分钟（本地还会覆盖 dev 的 `.next` 造成 500），
后者需要 FFmpeg + 中文字体 + 几分钟，放在部署前的验收清单里按需手工执行。

本地等价命令：

```bash
cd backend && pip install ruff && ruff check app tests && python -m compileall -q app tests && python -m unittest discover -s tests
cd ../frontend && npx tsc --noEmit
```

### 依赖锁定

`frontend/package-lock.json` 已入库，部署/CI 请用 `npm ci`（而不是 `npm install`），否则每次装出的依赖树可能不同：

```bash
cd frontend && npm ci --no-audit --no-fund && npm run build
```

### ruff 规则为何只开一小撮

`backend/pyproject.toml` 只启用 `E4/E7/E9/F/I`。这是有意的：风格类规则（行宽、命名、docstring）一次性套到一个
上万行的老仓库上，会产生几千行纯格式 diff，把真正的逻辑修改淹掉，评审时反而看不清。等结构收敛后再逐步加规则。

### `POST /api/extract` 现在需要登录

它会让**服务端出站**去抓抖音页面，匿名可用等于给任何人一个免费代理（耗资源、会把出口 IP 打脏、也是 SSRF 探测面）。
前端 `SourcePicker` 已自动带 `Authorization`；如果你自己写了脚本调这个接口，需要加：

```bash
curl -X POST http://localhost:8000/api/extract \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <登录拿到的 access_token>" \
  -d '{"share_text":"..."}'
```

新增护栏测试 `backend/tests/test_api_auth_coverage.py` 会遍历所有 `/api` 写方法检查鉴权依赖，
以后新加接口忘了 `Depends(get_current_user)` 会直接 CI 失败。

### 渲染不再阻塞 API（性能相关）

`pipeline` 里的逐帧绘制（Pillow）、FFmpeg 编码、音频拼接、ASR 对齐已统一改成 `asyncio.to_thread(...)`。
**表现**：渲染期间 `/api/health`、登录、任务状态轮询都不再卡住。
回归测试 `backend/tests/test_pipeline_nonblocking.py`（心跳推进 + 线程名双断言）。
注意：这只是"不卡"，**没有提高吞吐** —— 单机仍然一次只跑有限条视频，真正的水平扩展需要把渲染拆成独立 worker（见评审报告 P1 待办）。

## 视频风格与排版系统（本轮重构）

### 改了什么

| 问题 | 之前 | 现在 |
|---|---|---|
| 标题太长 | 压成一行、写死字号，直接冲出画面/被裁 | 逐字按像素折行 + 字号自适应（最低 62%），最多 `title_lines_max` 行，真放不下才省略号 |
| 字幕可读性 | 裸文字贴画面 | 圆角胶囊底 + 逐词高亮，超宽自动折两行；浅色主题自动白底+描边 |
| 卡片质感 | 纯色块 | 高斯模糊投影 + 顶部高亮短条 + 更合理的圆角/内边距 |
| 背景 | 线性渐变、每帧重算 | 渐变 + 径向暗角 + 中心柔光，并按（风格, 分辨率）缓存，逐帧只裁切 |
| 大字快闪 | 只有描边没有正文（黑底黑字，实际看不见） | 正文 + 投影 + 描边三层，深浅背景都锐利 |
| 知识图解 | 元素坐标写死、中部空白 | 坐标按画幅比例、点阵底纹、手机框重做、字幕条垂直居中 |

### 风格参数（`backend/app/styles.py`）

新增两个可选字段（有默认值，老风格不改也能用）：

- `title_lines_max`（默认 3）：标题最多折几行；
- `accent_bar`（默认 True）：卡片顶部是否画高亮短条。

### 怎么验收

```bash
# 生成 5 种风格的真实画面缩略图（需要中文字体）
cd backend && python scripts/generate_style_previews.py
# 输出到 frontend/public/style_previews/*.png —— 前端风格选择器直接读这些图
```

如果缩略图里中文是 □□□，说明字体没配好，按上一节"中文字体怎么来"处理；
`python scripts/fetch_cjk_font.py` 会在下载完成后**当场**用 `font_renders_cjk()` 校验并打印结果。

### 边界（如实）

- 仍是 Pillow 逐帧绘制：没有矢量图形、没有复杂缓动曲线、没有滤镜/粒子，表达力上限就在这；
  要更强的动效需要换 Remotion / Skia 渲染层，分镜数据结构与风格注册机制可复用。
- 知识图解风的仪表盘数值、双语字幕英文，仍是演示性内容，不代表真实数据（文件顶部有说明）。
- 人像位是占位框，不生成逼真人脸（合规要求）。

## 渲染 worker 化：把渲染从 API 进程里拆出来（可选开启）

### 为什么要拆

改造前渲染跑在 API 进程的 `BackgroundTasks` 里：一条视频的逐帧绘制会吃满 CPU，
API 的响应（含健康检查、状态轮询）跟着变慢；任务只存在于那个进程里，加机器没有意义，
进程重启就丢（有心跳自愈兜底，但那是补救不是设计）。

### 怎么开

1. `backend/.env` 里加 `WORKER_MODE=process`（API 改为只入队，不再自己渲染）；
2. 起 worker：`docker compose --profile worker up -d --build`；
3. 要更多吞吐：`docker compose --profile worker up -d --scale render-worker=3`
   （一个 worker 进程串行处理任务；扩副本而不是开线程，避免同机 CPU 互抢）。

自检：

```bash
docker compose logs -f render-worker            # 应看到「渲染 worker 启动」
curl -s localhost:8000/api/system/status | python -m json.tool | grep -A5 worker_mode
# worker_mode 应为 "process"，render_queue 里能看到 pending/running/done/failed 计数
```

### 回滚（一条命令回到改造前）

```bash
# backend/.env 里删掉 WORKER_MODE（默认 inline，行为与改造前逐字节一致）
docker compose up -d backend && docker compose --profile worker down
```

回滚是安全的：`inline` 模式**不写 payload_json**，所以哪怕 worker 还在跑也领不走这些任务
（`tests/test_render_worker.py::DispatchTests` 守着这条）。

### 队列语义（排障时看这里）

| 状态 | 含义 | 谁来改 |
|---|---|---|
| `pending` + `payload_json` | 已入队，等 worker 领取 | API 写入 |
| `running` + `claimed_by` | 已被某个 worker 领走（`hostname:pid`） | `claim_next_task()` |
| `done` / `failed` | 结束；失败原因在 `error`，退款见 `credits_used` | `run_pipeline` / worker |
| `running` 但心跳超时（默认 30 分钟） | worker 崩了 | `reap_stale_tasks()` 标失败并按单价退款 |

领取是**原子**的：`claim_next_task()` 用 `BEGIN IMMEDIATE` 拿 SQLite 写锁，多 worker 并发也不会领到同一条
（测试：20 条任务 × 4 线程，每条恰好被领一次）。

### 边界（如实）

- 队列用 SQLite 实现，**没有**引入 Redis/RQ：少一个中间件就少一处故障点，单机/小规模够用。
  真要扩到多机或上万任务，再换 Redis（接口形状可保持不变）。
- 沙盒里只验证了**单个 worker 的全链路**（入队 → 领取 → 执行 → 失败退款），
  多副本并发只做了线程级并发领取测试，没有在真实多容器环境压测。
- worker 进程被 `kill -9` 时，正在跑的任务会在心跳超时后被回收并退款，不是立刻察觉。

## 真人口播一键剪辑：需要 FFmpeg + 中文字体（可选开启）

用户上传自己拍的口播原片 → 自动剪掉换气/静音 + 生成并烧入字幕。这个功能**不是**文案生成那条链路，
它只依赖服务器上的 FFmpeg 与字体，任何一个缺失都会在**入口处就明确拒绝**（`/api/talking_head/capabilities`
会把缺什么写清楚），不会等用户点了才报 500。

### 1. 依赖（Debian/Ubuntu 的 backend 镜像已包含，非 docker 部署请自行确认）

```bash
apt-get install -y ffmpeg fonts-noto-cjk
```

镜像里已装；如果你用的是精简镜像，务必确认三件事：`ffmpeg` 可执行、带 `silencedetect` 滤镜、
带 `subtitles`（libass）滤镜。

### 2. 自检（推荐在切换流量前跑一遍）

```bash
docker compose exec backend python scripts/verify_talking_head.py
```

它会现场合成一条「说话-静音-说话-静音-说话」的 12 秒样片，跑完整链路并报数字，期望输出：

```
[1 FFmpeg 能力] PASS  ffmpeg=True silencedetect=True libass=True
[2 生成样片] PASS  12.00s 1080x1920 fps=30.0
[3 静音检测] PASS  期望 [(3500, 5500), (8000, 10000)] / 实检 [(3499, 5500), (7999, 10000)]
[4 剪辑计划] PASS  保留 8.48s / 剪掉 29.3%
[5 真实裁切] PASS  成片 8.47s（源片 12.00s）
[6 字幕烧制] PASS  底部亮像素=16328（有字幕像素）
[7 中文字体] PASS  Noto Sans CJK SC @ /usr/share/fonts/opentype/noto
```

任何一项 FAIL 都会打印对应的修复建议。第 6 项是**像素检查**（字幕是白字黑边，必然在底部带出一片亮点）——
FFmpeg 退出码为 0 不代表字幕真烧上了，所以不看退出码看像素。

### 3. 配置项（都有默认值，按需覆盖）

| 变量 | 默认 | 说明 |
|---|---|---|
| `FFMPEG_BINARY` / `FFPROBE_BINARY` | `ffmpeg` / `ffprobe` | 二进制路径；只有 ffmpeg 没有 ffprobe 时自动用 `ffmpeg -i` 兜底读时长 |
| `TALKING_HEAD_MAX_UPLOAD_MB` | 500 | 单条源片大小上限 |
| `TALKING_HEAD_MAX_DURATION_S` | 1800 | 单条源片时长上限（超长的先自己剪片段） |
| `TALKING_HEAD_CMD_TIMEOUT_S` | 1800 | 单个 FFmpeg/ASR 子进程超时 |
| `TALKING_HEAD_SUBTITLE_FONT` | 自动探测 | 想指定字体族名时填（默认走 `renderer.get_font_path` 的解析结果） |
| `CJK_FONT_PATH` | 空 | 没有系统字体时指向一个中文 TTF |
| `TALKING_HEAD_ASR_CMD` | 空 | 外部 ASR 命令钩子，见下 |

### 4. 字幕从哪来（三选一，都不需要改我们的代码）

1. **外部命令 + 官方样例脚本（推荐先试这个）**：

   ```bash
   # 装 ASR（CPU 上 small 模型对口播字幕够用，int8 量化内存约 500MB）
   docker compose exec backend pip install faster-whisper
   docker compose exec backend python scripts/asr_words.py --check   # 自检：可用后端与模型配置

   # backend/.env 加一行，重启后端
   TALKING_HEAD_ASR_CMD='python /app/scripts/asr_words.py'
   docker compose up -d backend
   ```

   样例脚本 `backend/scripts/asr_words.py`：收到 16k 单声道 wav 路径，向 stdout 打印词级时间戳
   （`[{"text":"你好","start":0.32,"end":0.58}, ...]`，单位秒；用 `start_ms` 写毫秒也认）。
   换 FunASR：`--backend funasr --model paraformer-zh`。模型下载走 HuggingFace / ModelScope，
   **服务器要能访问对应域名**；纯内网部署请用 TinyASR 或自己写脚本（契约见脚本头部注释）。

2. **TinyASR**（本项目已接入，`backend/native` + 模型文件就绪即自动启用，完全离线）；

3. **自己写脚本**：任何程序都行，只要「argv[1] = wav 路径，stdout 打 JSON，出错用非零退出码」。

三者都没有时**不会假装有字幕**：成片只做剪辑，`qc.talking_head.subtitle.reason` 里写明原因，
`subtitles.srt` 也不会生成。**ASR 跑起来之后失败也不影响出片**：降级为无字幕成片并在 qc 里写明原因，
不会让整条任务失败退款（用户要的首要是剪好的视频）。

### 5. 排障

| 现象 | 原因 | 处理 |
|---|---|---|
| 入口提示「这台服务器还不能做一键剪辑」 | 没装 FFmpeg 或缺 `silencedetect` | `apt-get install -y ffmpeg` 后重启 backend |
| 字幕勾选框是灰的（libass） | FFmpeg 编译时没带 libass | 换发行版官方包（Debian/Ubuntu 的都带） |
| 字幕勾选框是灰的（ASR） | TinyASR 未就绪且未配外部命令 | 见上面第 4 节 |
| 一个字都没剪（剪掉 0%） | 底噪太大被当成「一直在说话」 | 用「激进」档，或在请求里把 `noise_db` 调到 -30/-28 |
| 剪得太碎、语感被掐断 | 阈值过激 | 用「保守」档，或把 `padding_ms` 调大（如 200） |
| 成片字幕是方块 | 字体没被 libass 找到 | 装 `fonts-noto-cjk`，或设置 `CJK_FONT_PATH`；代码已强制传 `fontsdir` 并做中文渲染校验，校验不过会直接不烧 |

### 6. 边界（如实）

- 沙盒验证到「真实 FFmpeg 裁切 + 真实烧字幕」（12.00s → 8.47s，成片底部帧肉眼确认是清晰中文），
  **真实 ASR 未验证**（沙盒无模型/原生库，字幕段用 mock 词级时间戳跑通）。
- 只测了 1080×1920@30fps 的竖屏素材；横屏/4K/可变帧率未专门验证（会按源帧率重编码）。
- 真人口播走的是**同一条渲染队列**，所以 `WORKER_MODE=process` 对它同样生效，配额/退款规则也一致；
  多 worker 并发压测仍未做（与「渲染 worker 化」一节同一个结论）。
- 源片只做剪辑与字幕，**不做**内容审核预处理（它是用户自己上传的画面）；成片仍写入「AI 生成」标识元数据。
- 上传的源片落在 `backend/storage/talking_head/<source_id>/`，成片落在 `backend/storage/<task_id>/output.mp4`。
  源片**不会**随任务删除自动清理（用户可能想用同一条原片换档位重剪），磁盘紧张时按目录年龄手动清理即可，例如：
  `find backend/storage/talking_head -maxdepth 1 -mtime +7 -mindepth 1 -type d -exec rm -rf {} +`

## 历史记录保留策略与查询索引（跑久了才会疼的两件事）

### 1. 失败任务记录会自动清理（`HISTORY_RETENTION_DAYS`，默认 30 天）

`task_states` / `generation_tasks` 只增不减。**成功任务不删**（带着成片，是用户的历史资产），
但**失败任务没有任何产物**，只会一直拖慢历史列表、队列计数和心跳自愈扫描。
作者沙盒里 1299 行任务记录中有 1253 行是测试残留的 `failed` —— 真实部署跑一年也是这个量级。

服务启动时按下面的策略自动清理一次：

| 状态 | 超过保留期 | 处理 |
|---|---|---|
| `failed` | 是 | 删除状态行 + 对应的历史记录行 |
| `failed` | 否 | 保留（用户可能还在看报错原因） |
| `done` | 任意 | **永远不删**（成片文件是用户资产） |
| `pending` / `running` | — | 不碰（由 `reap_stale_tasks()` 心跳自愈负责） |

手动执行（一般不需要）：

```bash
docker compose exec backend python -m app.prune_history --days 30 --dry-run   # 先看会删多少
docker compose exec backend python -m app.prune_history --days 30             # 真的删
```

`HISTORY_RETENTION_DAYS=0` 表示完全不清理（想自己用外部任务做归档时用）。

### 1.5 源片/成片也会过期（`SOURCE_RETENTION_DAYS` 默认 7 天、`OUTPUT_RETENTION_DAYS` 默认 90 天）

上面清的是**记录**，这里清的是**文件**。`storage/` 只会变大：一条 1 分钟成片 1~3 MB，
日更 100 条一年就是几十 GB；磁盘写满不只是"新视频存不下"，SQLite 的 WAL 也在这块盘上，
会直接把任务打成 failed 并牵连整机。

| 对象 | 保留期 | 环境变量 | 处理 |
|---|---|---|---|
| 成片 `storage/<task_id>/` | 90 天 | `OUTPUT_RETENTION_DAYS` | 目录删除；`video_path` 置空 + `media_expired_at` |
| 源片 `storage/talking_head/<source_id>/` | 7 天 | `SOURCE_RETENTION_DAYS` | 目录删除（用户原片，含人像/声音，不宜久留） |

- 设 `0` = 该类不自动清理；`pending`/`running` 的任务目录与正在被引用的源片一律跳过。
- 任务记录与账单不删，用户能看到「成片已过期」；接口 `GET /api/tasks/{id}`、`GET /api/history`
  返回 `media_expired: true`，前端据此显示提示而不是坏掉的播放按钮。
- 入口三处：启动自动跑一次、`python -m app.expire_media --dry-run` 预览、管理端「系统状态」页按钮（写审计）。
- 与定价的关系：定价里的存储成本按「成片 + 源片 GB × 保留月数」折算，
  **改这两个保留期后要同步 `storage_months`**，否则成本口径会和实际占用对不上。

### 1.6 数据库迁移：起来就自动补齐，升级前先备份

schema 版本存在 SQLite 的 `PRAGMA user_version` 里，启动时 `init_db()` 按顺序跑未应用的迁移
（`app/db/migrations.py`，当前目标 `v5`）。老库（版本 0）也能平滑追上：每条迁移都是幂等的。

```bash
# 升级前（强烈建议）：先备份库文件 + 确认版本
docker compose exec backend sh -c 'cp storage/app.db /tmp/app.db.bak && \
  python -c "from app import db; print(db.schema_info())"'
# 升级后看日志应该出现：[startup] 数据库 schema=v5/5（已最新）
```

迁移是「只往前走」的：**没有自动回滚**。需要回退时用备份恢复（SQLite 单文件，`cp` 回去即可）。
加新迁移的唯一要求：版本号连续递增、函数幂等、不改已经发布过的条目。

### 2. 加了两个索引（`init_db()` 里 `CREATE INDEX IF NOT EXISTS`，老库自动补上）

| 索引 | 服务的查询 | 之前 | 现在 |
|---|---|---|---|
| `idx_generation_tasks_user_created (user_id, created_at DESC)` | `/api/history` | `SCAN g` + 临时 B 树排序 | `SEARCH g USING INDEX`，排序消失 |
| `idx_task_states_status_updated (status, updated_at)` | 队列计数 / 心跳自愈 | `SCAN task_states` | 覆盖索引查找 |

这两条不改变任何业务行为，只是把"数据量一大就慢"的隐患提前消掉；
`tests/test_history_retention.py` 用 `EXPLAIN QUERY PLAN` 断言了查询确实走索引（防止以后被改回去）。

### 3. 边界（如实）

- SQLite 单文件方案的定位没变：真要上多机/高并发，换 PostgreSQL 时这两个索引照样需要，但迁移不是零成本。
- 保留策略只按"失败 + 时间"两个维度，**没有**做按用户/按大小的配额清理；单机磁盘紧张时仍需外部监控。

## 日志与排障：结构化日志 + request_id

### 1. 现在每条日志都是一行 JSON（生产环境默认）

```json
{"ts": "2026-12-31T10:12:33.412+00:00", "level": "INFO", "logger": "access",
 "msg": "POST /api/talking_head/render -> 200", "request_id": "9f3c2a1b7d4e5061",
 "method": "POST", "path": "/api/talking_head/render", "status": 200, "duration_ms": 412}
```

- 字段固定：`ts / level / logger / msg / request_id` + 该条日志自己的字段（`path`、`status`、`duration_ms`…）；
- 未捕获异常额外带 `exc`（完整堆栈字符串），一次请求的所有日志用 `request_id` 串起来；
- 开发环境默认仍是人眼可读格式（`2026-12-31 10:12:33 INFO [rid] access: ...`），
  本地调试不用看 JSON。

| 变量 | 默认 | 说明 |
|---|---|---|
| `LOG_FORMAT` | 生产 `json` / 其它 `text` | 强制 `json` 或 `text` |
| `LOG_LEVEL` | `INFO` | 标准 logging 级别 |

### 2. request_id：用户报障时最有用的一个信息

- 每个请求都有 `request_id`：调用方传了 `X-Request-ID` 就用它（方便和前端/网关串起来），
  没传就生成一个；**响应头一定回写** `X-Request-ID`；
- 未捕获异常的 500 响应体里也带 `request_id`：

  ```json
  {"detail": "服务器内部错误，请查看后端日志", "request_id": "9f3c2a1b7d4e5061"}
  ```

  用户把这段贴过来，运维执行 `docker compose logs backend | grep 9f3c2a1b7d4e5061` 就能拿到那一次请求的完整上下文；
- 健康检查与静态资源**不记访问日志**（否则每天几十万行噪音，真正的问题被淹掉）。

### 3. 常用排查命令

```bash
# 只要错误
docker compose logs backend --since 30m | grep '"level": "ERROR"'

# 某个请求的完整上下文
docker compose logs backend | grep 9f3c2a1b7d4e5061

# 最慢的 10 次请求
docker compose logs backend | grep '"logger": "access"' \
  | jq -r '[.duration_ms, .path] | @tsv' | sort -rn | head -10
```

> 如果同时开着 uvicorn 自带访问日志，会出现"同一次请求两条记录"（uvicorn 一条、我们一条结构化）。
> 想只保留结构化日志，用 `uvicorn ... --no-access-log`（或在 compose 的 command 里加这个参数）。

### 4. 边界（如实）

- 日志写 stdout（容器标准做法），**没有**内置轮转/采样：量大时请在宿主侧用 docker 的 `log-opts` 限制
  （`max-size`/`max-file`），或接 Loki/ELK；
- 只做了"单条日志的结构化"，**没有**接入分布式追踪（OpenTelemetry）：跨 API/worker 的链路
  目前靠 `request_id` + `task_id` 两个字段人工串；
- `request_id` 是"每次 HTTP 请求"级别，worker 里执行的任务没有 HTTP 请求，日志里
  `request_id` 为 `-`，靠 `task_id` 定位。

## 口癖剔除（嗯 / 呃 / 那个 / 然后）

气口只处理"沉默"，真人说话还有大量**有声音的废字**。口癖剔除把它们也剪掉，
字幕里同步消失（词落在剪切区间内，重映射时自动丢弃）。

| 档位 | 剪什么 | 误伤风险 |
|---|---|---|
| `off` | 不剪 | 无 |
| `safe`（一键成片默认） | 纯语气词：嗯/呃/额/啊/唉/唔/哦/噢/咦/呀/哈/呐（含"嗯嗯"这种重复） | 极低 |
| `standard` | safe + 「那个/这个/就是」**且**必须满足上下文条件（紧挨 ≥350ms 的停顿，或紧挨着重复一次） | 低 |
| `aggressive` | standard + 话语标记（然后/其实/反正/怎么说/对吧/你知道/所以说），同样要上下文条件 | 中（建议先预览再成片） |

两条硬规则：

1. **拉长的语气词不剪**：单字持续 >900ms 的"嗯～～"带情绪，剪掉像卡帧；
2. **剪过头就放弃**：加了口癖剔除后若只剩不到源片 **30%** 的内容，自动退回"只剪气口"，
   并在 `qc.talking_head.fillers.reason` 里写明。宁可多留两个"那个"，也不给你一条几乎空白的成片。

依赖：口癖识别需要**词级时间戳**，也就是必须启用语音识别（TinyASR 或 `TALKING_HEAD_ASR_CMD`）；
没有 ASR 时自动跳过，`plan` 会返回 `fillers.available=false` 并说明原因，不会假装剔过。

排障：

| 现象 | 原因 | 处理 |
|---|---|---|
| 口癖下拉框有效但成片没变化 | 没启用 ASR，或识别出的词表里没有口癖 | 看 `qc.talking_head.fillers.detected`；为 0 说明确实没识别到 |
| "那个视频"被误剪 | 用的是 `aggressive`/`standard` | 降回 `safe`（只剪语气词） |
| 口癖剔了但这句字幕也没了 | 该词正好是被剪掉的口癖 | 预期行为；如需保留请把档位调低 |
