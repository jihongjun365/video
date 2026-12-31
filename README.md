# 一句话生成口播视频 - MVP

根据对话里逐步验证的技术方案做出的独立全栈 MVP 项目：**后端 Python (FastAPI)** + **前端 Next.js**。当前支持 4 种风格：卡片口播风、大字快闪风、图标动画风、知识图解风（HyperFrames风格），支持从抖音分享链接提取爆款文案，并带有用户注册登录+生成额度控制（商业化基础能力）。

对应的完整技术评估文档：`AI数字人口播视频生成_技术评估与PRD.md`（本项目是其中第七、八、十章验证逻辑的工程化落地）。

## 这个 MVP 能做什么

用户在网页上粘贴一句话/一段文案，选一种风格（卡片口播风 / 大字快闪风 / 图标动画风），点击生成，后端自动跑完整链路：

```
文案 → 拆分场景 → TTS配音(edge-tts，失败自动回退静音占位)
     → 按音频真实时长校正字幕时间戳 → 按所选风格逐帧渲染画面
     → FFmpeg编码导出(含PRD第七章修复的正确码率/采样率参数) → 质检 → 返回视频
```

前端轮询任务状态，生成完成后可以在线预览和下载。

**知识图解风（hyperframes_explainer）是单独的渲染引擎**（`hyperframes_renderer.py`），一段文案自动映射成标题+信息卡片+对话气泡+清单+仪表盘+人像位+字幕条的组合，不是逐词高亮字幕的结构，走的是另一套分镜数据格式（`script_builder.build_hyperframes_scene_script()`）。前端完全不需要感知这个差异——`style_id` 一样是从 `/api/styles` 拿到的列表里选，后端 `pipeline.py` 内部按 `style.engine` 字段自动分发到对应的生成流程。这个"新增风格不用动前端、甚至不用动任务编排主干"的效果，正是 PRD 第十章验证的风格可插拔机制在真实代码里的体现。

该风格的内容生成优先调用 LLM 做结构化抽取（`llm_extract.py`，需配置 `OPENAI_API_KEY` 环境变量），失败或未配置时自动回退到按句子顺序硬分配的启发式规则，两条路径互不影响主流程是否能跑通。

## 爆款文案提取功能（新增）

前端页面顶部可以粘贴从抖音App分享出来的文本（含链接），点击"提取文案"后调用后端 `POST /api/extract`，解析出视频的文案（description）和无水印视频地址，可以一键填入下方文案框直接用来生成自己的视频。

**技术原理**（已通过公开资料核实，非编造）：短链接(v.douyin.com)重定向 → 从真实URL提取video_id → 请求抖音分享页(`iesdouyin.com`，不需要登录/Cookie) → 解析页面内嵌的 `_ROUTER_DATA` JSON拿到文案和播放地址 → 把地址里的`playwm`换成`play`去水印。这是多个独立开源项目长期采用的同一套原理。

**务必在正式使用前读完这几条**：

1. **只实现了抖音**。快手、微信视频号的解析方法作者没有找到同等可靠、长期稳定的公开方案，`video_extract.py` 里对应函数会直接抛出"暂未实现"的错误，不是bug，是刻意的选择（不想交付一个没把握的实现给你）。如果后续要支持，需要单独调研这两个平台的技术方案。
2. **这是非官方逆向方法，没有任何保障**。抖音随时可能调整页面结构、加风控，导致这段代码失效。建议：做好失败提示（已做）、控制调用频率避免被封IP、关注开源社区（如 `Evil0ctal/Douyin_TikTok_Download_API`）的更新动态。
3. **这段代码里真正发网络请求的部分，没有在沙盒环境里对接真实抖音服务器测试过**（沙盒没有通用公网访问权限）。只对"HTML解析逻辑"本身用模拟数据做了单元测试，验证了文案提取和去水印替换没有bug，但"请求到真实服务器拿到正确数据"这条路径需要你部署后用一条真实链接验证。
4. **合规风险，务必注意**：提取到的文案和视频版权属于原作者。"模仿爆款"应该理解为学习其结构/节奏/话术套路后产出自己的原创内容，而不是直接拿别人的文案和视频换皮发布——这涉及侵权风险。建议产品里对用户做相应提示，不要把这个功能包装成"一键盗用"。

## 用户系统与生成额度（新增，商业化基础能力）

新增 `db.py`（SQLite用户/任务数据）+ `auth.py`（密码哈希+签名令牌，纯标准库实现，不依赖第三方认证框架）+ `/api/auth/register` `/api/auth/login` `/api/auth/me` 三个接口。`/api/generate` 现在要求登录（`Authorization: Bearer <token>`），每次生成请求会先扣减1点额度，扣减失败（额度不足）直接拒绝请求；如果生成过程中失败，会自动退回额度，不让用户因为系统故障白白损失次数。新用户注册默认送 5 次免费额度（`db.py` 里的 `DEFAULT_FREE_CREDITS`，可直接改）。

**这部分的核心逻辑（密码哈希校验、令牌签发校验、额度扣减/退款、重复邮箱拦截）已经在沙盒环境里用真实SQLite文件+标准库函数跑通验证过**，不是只过了语法检查——这些逻辑不依赖网络/GPU，是这几次扩展里少有的能在当前环境完整验证的部分。

**如实说明的简化**（见 `auth.py`/`db.py` 文件内注释）：
- 令牌没有做吊销机制，用户改密码后旧令牌在过期前依然有效
- SQLite是单文件数据库，正式商业化、并发量变大后建议换PostgreSQL/MySQL
- 没有做支付/充值功能，额度用完了目前只能在数据库里手动改，接入支付是明确的下一步
- 密码强度只做了"长度>=6位"的最基本校验，没有做复杂度规则

**本地测试这个功能**：先调用 `POST /api/auth/register`（body: `{"email": "a@test.com", "password": "123456"}`）拿到 `access_token`，再用这个token作为 `Authorization: Bearer <token>` 请求头调用 `/api/generate`。前端页面也已经接入了注册/登录面板，刷新页面会自动用本地存的token尝试恢复登录状态。

## P0 / P1 / P2 功能完善（2026-12）

对标调研见 `PRODUCT_ANALYSIS_2026.md`。按报告路线图已完成以下工程改造（真实完成度与验证边界见 `ARCHITECTURE_AND_PRODUCT.md` 第四节）：

- **P0 合规与可用性**：全风格显式「AI生成」标识 + MP4 元数据隐式标识链路；内容安全审核网关协议与生产环境 fail-closed；计费口径统一为「1 次 = 1 额度」且「人像口播」如实改名为静态贴图；任务状态持久化到 SQLite（不再依赖内存字典）；修复人像上传无返回值、简单风格失败不退款两个既有缺陷。
- **P1 产品力**：8 个行业模板（一键带出话术骨架/风格/模式）、一次最多 10 条批量生成（逐条审核 + 原子扣额度）、国内商业 TTS 网关适配与降级链、抖音文案结构拆解与原创提醒。
- **P2 规模化基础**：音色目录（多语种/商业扩展）、单机排队保护、用户用量统计、导出成功后自动清理逐帧 PNG。

**验证**：后端 `python -m unittest discover -s tests -v` 13 项全通过；前端 `npx tsc --noEmit` 通过（同时修复了原有的 JSX 引号转义与类型错误）。
**未验证边界**：沙盒无 FFmpeg、无国内镜像/商业 API 密钥，真实视频编码写入元数据、真实内容审核网关、真实商业 TTS 与抖音网络请求均需部署后实测；国标 GB 45438-2025 附录 E 元数据精确字段名需法务核对。

## 目录

```
mvp_project/
  backend/    FastAPI 后端，见 backend/README.md 的运行说明和部署注意事项
  frontend/   Next.js 前端，见 frontend/README.md 的运行说明
```

## 本地跑起来（两个终端分别启动）

```bash
# 终端1：后端
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

# 终端2：前端
cd frontend
npm install
npm run dev
```

打开 `http://localhost:3000`。

## 如实说明：这个 MVP 的真实完成度边界

这份代码经过了语法检查（`py_compile`全部通过），渲染引擎的核心逻辑（风格注册机制、逐帧绘制、FFmpeg编码参数）已经在之前的 PoC 环节里用同样的实现方式真实跑通并产出过可播放的 mp4。但由于当前对话所在的沙盒环境没有安装 FastAPI/edge-tts，也没有 Node.js 的 npm 环境，**这份代码没有在沙盒里以"启动服务器+发请求"的方式做端到端联调**，这一步需要你在自己的开发机或服务器上完成。建议第一次跑起来时按这个顺序排查：

1. 先确认 `backend/README.md` 里"部署注意事项"第1、2条（中文字体路径、FFmpeg是否为完整版）——这两条是本项目在验证阶段真实踩过的坑，大概率也是你本地第一次跑会卡住的地方。
2. 用 `/docs` 自带的 Swagger 页面先把后端单独跑通（提交一个任务，轮询到 `done`，能下载出一条 mp4），确认后端没问题后再接前端。
3. 已知的商业化缺口（无用户体系、无次数限制、任务状态存内存不持久化）在两份 README 里都列了，这是 MVP 阶段的合理简化，不是遗漏。

## 下一步可选的迭代方向

**知识图解风目前的已知简化（如实说明，见 `hyperframes_renderer.py` / `script_builder.py` 文件头部注释）：**
- 文案到图解元素的映射是硬编码的启发式规则（第1句当标题、第2句当对话气泡、其余当清单），不是LLM语义理解，内容准确度有限，升级路径是接入LLM做结构化抽取
- 仪表盘数值是固定演示值(0.8)，没有从文案提取真实数据支撑
- 双语字幕条的英文是空的，没有接入翻译API，不伪造翻译内容
- 人像位是纯色块占位，不生成任何逼真人脸——这是刻意的选择，不是技术限制，正式产品这个位置应该放真实授权照片

**其他方向：**
- 接入真实人像/数字人图层（PRD第二章的RVM/MODNet方案）
- 渲染引擎从 Pillow 换成 Remotion，获得更强动画表达力（PRD第八章有对应关系说明）


## 真实人像图层接入（新增，RVM抠图）

新增 `portrait_matting.py` + `POST /api/upload_portrait` 接口。流程：用户上传一张人像照片 → 后端尝试用 RVM (RobustVideoMatting) 做抠图 → 做色调匹配（降低"贴图感"）→ 生成时传入 `portrait_id`，会把人像图层合成到"卡片口播风/大字快闪风/图标动画风"这3种简单风格的画面里（知识图解风有自己独立的人像占位元素，不接受外部照片，见该风格设计说明）。

**这次的验证情况，分两部分如实说明：**

1. **色调匹配 + 图层合成逻辑**（`tone_match_overlay` / `composite_portrait_on_background` / `render_portrait_layer`）：纯PIL图像处理，不依赖模型权重，**已经用真实图片在当前环境测试验证过**——确认alpha通道不受色调叠加影响、RGB确实发生了预期的色调变化、合成逻辑不报错。

2. **RVM抠图推理部分**（`matte_portrait` 函数核心逻辑）：**没有在当前环境验证过真实推理效果**，因为没有GPU也没法联网下载模型权重文件。代码按RVM官方项目(PeterL1n/RobustVideoMatting)公开的输入输出接口约定编写，语法和调用方式是对的，但"真的抠出一张干净的人像"这件事需要你部署后用真实模型文件验证。模型下载地址已经写在 `portrait_matting.py` 文件头部注释里。

**优雅降级设计**：模型文件不存在、或者推理过程报错，`matte_portrait()` 会返回 `None` 而不是抛异常崩溃整个生成任务——`/api/upload_portrait` 接口在这种情况下会直接用用户上传的原图（不抠图），并在响应里用 `matting_applied: false` 如实告知前端，不会假装做了抠图。

**如何测试**：先下载RVM的onnx模型文件放到 `backend/models/rvm_mobilenetv3_fp32.onnx`（或设置环境变量 `RVM_MODEL_PATH` 指向你放的位置），调用 `/api/upload_portrait` 上传一张人像照片，检查返回的 `matting_applied` 是否为 `true`，再把拿到的 `portrait_id` 填进 `/api/generate` 请求里的同名字段，生成的视频里应该能看到人像图层。如果 `matting_applied` 一直是 `false`，先检查模型文件路径对不对、`onnxruntime` 有没有正确安装。


## 体验细节：风格缩略图 + 生成历史记录（新增）

**风格缩略图**：`StyleSelector.tsx` 现在会展示每种风格的真实预览图（`frontend/public/style_previews/{style_id}.png`），不是文字描述配占位图。这些缩略图是用项目自己的渲染引擎(`renderer.py`/`hyperframes_renderer.py`)**真实渲染出来的画面截帧**，已经在当前环境里实际生成验证过。新增风格后，运行 `python backend/scripts/generate_style_previews.py` 会自动重新生成全部缩略图，不需要手动画图或找素材。

**生成历史记录**：新增 `GET /api/history` 接口，从之前已有的 `generation_tasks` 表读取该用户最近20条生成记录，检查对应视频文件是否存在于磁盘并给出下载链接。前端新增 `HistoryPanel.tsx`，登录后可以展开查看历史记录。

**如实说明的简化**：历史记录没做分页（固定最近20条）；如果服务重启，内存里的实时任务状态(`pipeline.TASKS`)会丢失，但历史记录本身存在SQLite里不会丢，`/api/history` 是按磁盘文件是否存在来判断有没有视频，不依赖内存状态，所以重启后历史记录的视频链接依然可用。


## 商业化补充（P0级别缺口，本轮实现）

这轮是从"顶级商业顾问/产品经理"视角审视整个系统缺什么才能真正商业化上架，完整缺口清单见对话记录，这里只记录**本轮已经实现的部分**：

1. **真实支付/充值系统**（`payment.py` + `db.py` orders表）：套餐定义（体验包/基础包/专业包/工作室包）、下单、mock支付（开发测试用）、重复支付回调防护。**完整流程已在沙盒里用真实SQLite测试通过**：下单→支付→额度发放→重复回调不会重复加钱，全部验证过。真实支付宝/微信支付对接需要你自己的企业商户资质，`payment.py`里的`real_payment_webhook()`函数写清楚了具体对接步骤。
2. **AI生成内容标识**（`renderer.py` 的 `render_ai_disclosure_label`）：所有生成视频画面角落固定显示"AI生成"标识，对应《人工智能生成合成内容标识办法》的强制要求，不受风格切换影响。
3. **内容安全审核钩子**（`content_moderation.py`）：优先调用阿里云/腾讯云内容安全API（需配置），没配置时只做基础格式检查并如实提示"未启用专业审核"，不会假装审核通过。**没有自己编写敏感词库**——这类专业判断应该交给正规内容安全服务商，而不是由个人拼凑关键词表。
4. **管理后台数据接口**（`GET /api/admin/stats`）：用户数、生成量、已支付订单数、总营收、待支付订单数，用环境变量`ADMIN_EMAILS`白名单做最简单的权限控制。
5. **用户协议与隐私政策草稿**（`legal/用户协议与隐私政策_草稿.md`）：明确标注"草稿，需法务审核"，同时列出了ICP备案/算法备案/支付资质等平台资质清单（这部分不是代码能解决的，必须找专业渠道实际办理）。
6. **前端充值面板**（`PackagesPanel.tsx`）：展示套餐、下单、模拟支付。明确标注"仅开发测试环境"，提醒上线前必须换成真实支付渠道并删除mock_pay接口的对外暴露。

**尚未处理、明确留给你决策或需要你去实际申请的部分**（见对话里的完整分层清单）：ICP备案/算法备案（必须实际申请，任何技术方案都代替不了）、内容质量天花板（真人像/数字人）、素材库厚度、批量生成、邀请分销、多平台导出适配、数据埋点、正式的角色权限系统。


## 上线版本补充（本轮：从"能收钱"推进到"按业界标准方式能收钱"）

1. **支付宝沙盒真实对接**（`alipay_service.py`，基于业界广泛使用的 `python-alipay-sdk`）：已核实支付宝沙盒环境个人开发者无需企业资质即可申请。代码遵循SDK官方文档编写，但受限于当前环境无法联网+无真实沙盒密钥，**没有发起过真实网络请求验证**，需要你申请沙盒应用后亲自测试一次完整支付流程。`/api/orders` 现在如果检测到支付宝已配置，会直接返回真实支付链接；未配置时沿用之前的mock流程。新增 `/api/payment/alipay/notify` 异步回调验签接口。
2. **环境隔离强制检查**（`config.py`）：不再只是代码注释里"记得删"的提醒，而是运行时强制检查——`APP_ENV=production` 时，默认密钥、`CORS=*`、未配置管理员邮箱，任何一项不达标会直接拒绝启动；`mock_pay` 接口在生产环境下调用直接403，不依赖"记得手动删除代码"。
3. **部署配置齐全**：`Dockerfile`（前后端各一份）、`docker-compose.yml`、`.env.example`（标注了每个环境变量是什么、从哪申请）。
4. **`DEPLOYMENT.md` 上线检查清单**：明确拆分"代码已处理好的部分" vs "必须你本人完成的部分"（法律资质、企业支付商户号、ICP备案这些任何代码都替代不了的事），避免产生"代码写完了=能上线了"的误解。

**这次新发现并修复的真实bug**：`main.py` 新增的支付宝回调接口用到了 `Request` 类型但忘记从 `fastapi` 导入，`CreateOrderResponse` 也漏加了新的 `pay_url` 字段——都是在交付前自查时发现的，已修复。


## 对照截图补充：创作模式体系 + 兑换码（本轮）

### 兑换码系统（`db.py` 新增表 + `POST /api/redeem`）
创建兑换码（后台手动插入或后续加管理接口）、核销发放额度、同一用户重复核销拦截、超过使用上限拦截——**全部用真实SQLite测试通过**：创建→核销→重复核销拦截→超限拦截→无效码拦截，全部是真实跑出来的结果。前端 `PackagesPanel.tsx` 新增了兑换码输入框。

### 创作模式注册体系（`creation_modes.py` + `GET /api/creation_modes`）
对照你发的截图，定义了6种创作模式（动效解说/照片口播/数字人口播/图转视频/图解视频/知识动画），每个模式标注了**真实的完成度**：

| 模式 | 状态 | 如实说明 |
|---|---|---|
| 照片口播 | `live` 真实可跑 | 人像抠图+合成已实现并测试过 |
| 动效解说 | `partial` 部分可跑 | 文案配音+字卡是真的；场景素材上传做背景这次刚加 |
| 数字人口播 | `partial` 有差距 | **目前只是人像静态贴图，不是真正的数字人开口说话**，和截图描述有实质差距，不建议按这个名字对外宣传而不说明清楚 |
| 图转视频 | `coming_soon` | 没做，需要额外开发小红书笔记解析 |
| 图解视频 | `coming_soon` | 没做，我们只产出视频没有静态长图输出 |
| 知识动画 | `coming_soon` | 参考截图里这个模式本身也标"开发中"，不是人家已上线的功能 |

这是故意不把"数字人口播"标成`live`的——如果直接对外卖"数字人口播"却只给静态贴图效果，这是会伤产品信誉的事，标清楚比好看更重要。

**尚未完成，如实列出**：场景素材上传后真正接入渲染流程（Ken Burns背景替换）、PPT/PDF课件解析、语速调节、用途导向的模式推荐向导、按分钟/按张的差异化计费（目前仍是扁平"1次=1额度"）。这些是下一步要做的，这次优先把兑换码和模式框架先落地。

---

## UI / 流程 / 业务重构（本轮：三步极简工作台）

围绕「用户端尽可能简洁简单，所有复杂任务都放在后端，用户少操作」，把原来同屏堆叠多个「第一步」的表单收敛成**三步线性流程**：

| 步骤 | 组件 | 用户操作 | 后端承担 |
|---|---|---|---|
| 01 选内容来源 | `frontend/components/SourcePicker.tsx` | 四选一：行业模板 / AI 扩写 / 爆款拆解 / 自己写（互斥 Tab） | `/api/bootstrap` 一次下发模板、技能、风格、模式、音色、系统状态与用户额度；`/api/expand_skill`、`/api/extract` 负责扩写与结构拆解 |
| 02 编辑文案与成片设置 | `frontend/components/Workspace.tsx` | 改【】里的真实信息、选画面风格；模式/音色/语速/场景素材/静态人像收进「高级设置」；批量模式按行输入 | `_resolve_generation_options()` 按模板自动带出推荐 `style_id`/`mode_id`，接口未显式传参时后端自动补全，前端无需理解参数组合 |
| 03 任务与成片 | `frontend/components/TaskCenter.tsx` | 查看排队/生成中/已完成/失败、预览、下载、刷新历史 | `/api/tasks/{id}` + `/api/history` + SQLite `task_states` 持久化，轮询合并实时状态 |

- **首屏聚合**：新增 `GET /api/bootstrap`，一次请求返回全部目录 + 系统真实状态；带 token 时附带用户额度、用量与充值套餐，避免旧版多点并发失败。系统状态同时在无 token 时可用。
- **充值与合规**：`TopUpSheet.tsx` 替代旧 `alert()` 弹窗，支付宝已配置时跳 `pay_url`，未配置时走仅开发可用的 `mock_pay`；顶部/底部合规栏如实展示「AI生成」显式+隐式标识、静态人像贴图非口型同步、审核降级告警与 TTS 真实来源。
- **替代旧组件**：页面入口 `app/page.tsx` 已挂载 `Workspace`，`globals.css` 为新布局重写；旧 `HistoryPanel.tsx` / `PackagesPanel.tsx` 不再接入主流程，其能力由 `TaskCenter.tsx` / `TopUpSheet.tsx` 承接。
- **同域 API 代理**：`app/api/[...path]/route.ts` 替代裸 `rewrites` 转发 `/api/*`；后端容器未启动或连接被拒时返回结构化 JSON 503（写明 backend 地址与排查命令），避免 Next 裸 rewrite 吐出纯文本 `Internal Server Error` 导致前端 `res.json()` 崩溃
- **验证**：`backend` 16 项 unittest 通过（含 `/api/bootstrap` 与模板默认参数解析），`frontend` `npx tsc --noEmit` 与 `npm run build` 通过。受沙盒无 FFmpeg/外部服务限制，真实视频编码与真实网关调用仍未端到端验证。

---

## 日产 100 条获客口播视频（批量工厂）

围绕「100 篇文案 → 100 条获客视频」的真实产能需求，在顶部导航新增 **「日产100条」** 工作台（`frontend/components/FactoryPanel.tsx`），把原来每次最多 10 条、还需要手动多批提交的流程做成自动排产：

1. **01 准备文案**：
   - `POST /api/scripts/generate`：填业务 / 目标人群 / 卖点 / 行动指引 / 数量（1–100），后端 `batch_factory.py` 用 8 种开场 × 6 种论证 × 4 种行动指引 × 卖点轮换，确定性组合出 100 篇不重复口播文案。**默认引擎是「模板组合（非 AI）」，返回值 `ai_generated=False` / `source=template_combo` 如实标注**；显式选 `engine=llm` 才真实调用 LLM（单次≤10，未配置 `OPENAI_API_KEY` 直接 503，不假装扩写）。文案阶段不消耗额度。
   - `POST /api/scripts/import`：支持 TXT 每行一条或 CSV（自动识别「文案/text/script」列），自动去编号、去重、剔除空行与超 600 字条目。
2. **02 确认清单与成片设置**：按「获客引流」技能自动匹配推荐风格与创作模式，文案逐条可编辑/删除/去重/导出 CSV，复杂参数收进高级设置；展示可用文案数、待排产数、剩余额度与实时队列占用。
3. **03 自动分批排产与进度**：前端按后端 `batch_texts_limit=10` 自动拆批调用 `/api/generate/batch`；遇到队列满（429）自动等待 5 秒重试，**不绕过后端排队保护与内容审核**；展示已完成 / 排队生成中 / 失败未通过 / 提交进度，支持暂停/继续、失败项重试、逐条预览下载与「成片清单 CSV」导出。
4. **配套后端能力**：`GET /api/queue/status` 暴露实时排队占用；`GET /api/history?limit=200` 解决默认 20 条历史看不到当日 100 条的问题；`MAX_QUEUED_TASKS` 环境变量允许在性能足够的机器上把排队上限从默认 10 放宽到 20–50（见 `backend/.env.example`）。

**诚实说明**：单机渲染并发默认为 2，100 条按队列顺序生成，不会瞬间全部完成；模板组合文案需用户核对真实业务信息，不含绝对化/功效承诺用语。所有成片仍带「AI生成」显式标识与 MP4 元数据隐式标识，且逐条经过内容审核与 1 条 = 1 次额度计费。

验证：`backend` 22 项 unittest 全部通过（含 100 篇去重/长度/合规、导入清洗、LLM 缺失 503、10 批×10 条排产与 100 条历史可见性），`frontend` `tsc --noEmit` 与 `npm run build` 通过。

### 内置官方审核 SDK 适配器（免自建网关 + 免费额度方案）

`backend/app/moderation_adapters.py` 直接对接腾讯云天御 TMS（`MODERATION_PROVIDER=tencent_tms`）与阿里云内容安全增强版（`aliyun_green`），不需要再自己部署 HTTP 网关；官方 SDK 免费，云端 API 有新用户免费额度（腾讯云 TMS 3000 条 / 15 天，足够日产 100 条试用；之后约 7.5 元/月；阿里云增强版 7.5 元/万次约 2.25 元/月）。`Review` 与未识别返回结构一律 fail-closed。完整价格对比、来源与配置步骤见 `DEPLOYMENT.md` 末节；适配器已用 SDK 桩测试覆盖，真实云账号联调需部署方自测。

验证：`backend` 26 项 unittest 全部通过，`frontend` `tsc --noEmit` 与 `npm run build` 通过。

### 本地语音识别（TinyASR）：字幕对齐 + 配音质检

[TinyASR](https://github.com/dkaraush/tinyasr) 是**离线、免费、Apache-2.0 可商用**的 ASR 模型（中文 35.5 MiB，自带词级时间戳）。它是「语音→文字」，**不能当 TTS 用**，因此接在 TTS 之后：用真实时间轴把字幕对齐到配音（替代按字数估算），并用「转写 vs 原文」的相似度自动发现念错/截断/静音（写入 `qc.asr`）。字幕文字仍取原文，只借用它的时间轴；未编译原生库时如实降级并在 `qc.subtitle_alignment` 标记 `estimated`。启用：`bash scripts/build_tinyasr.sh`（需 Rust）。

### 多行文案渲染修复

Pillow 的 `textlength()`（内部 `FreeTypeFont.getlength()`）遇到含 `\n` 的文本直接抛 `ValueError: can't measure length of multiline text`，一条带换行的文案就能让整条渲染任务失败。现在改成**三层防御**，任何一层单独都能挡住：

1. **入口清洗**：`POST /api/generate`、批量接口、`batch_factory` 提示词字段、`pipeline.run_task` 都先过 `text_layout.sanitize_text()` —— `\r \n \t \v \f`、C0/C1 控制字符、DEL、U+2028/U+2029、零宽字符（U+200B–U+200D、U+FEFF）统一压成空格并合并连续空白，脏字符不入库；
2. **测量兜底**：所有文本宽度走 `text_layout.measure_width()`，多行按最长行取宽，并且用 `except Exception` 兜底（按字符数估宽），永不把 Pillow 的异常抛给上层；
3. **绘制前压平**：`renderer.py` / `hyperframes_renderer.py` 里**每一个** `draw.text` 都经 `safe_text()`（单行排版元素强制 `single_line`），新增元素忘包就会被测试抓到。

回归测试 `backend/tests/test_multiline_regression.py` 不靠人工核对：它把 `ImageDraw.textlength` / `ImageDraw.text` 换成探针（收到含换行/控制字符的文本立刻失败），再把所有风格 + 图解风的每类元素用一份“脏文案”全量渲染一遍。

顺带修掉两个相关坑：知识图解风英文字体写死 `/usr/share/fonts/liberation-sans/...`（Debian 实际路径是 `truetype/liberation/`，带英文副字幕会 `OSError`）；以及精简容器/CI 没有中文字体导致的「未找到可用的中文字体」—— 现在支持 `CJK_FONT_PATH` 指定字体，并提供 `backend/scripts/fetch_cjk_font.py` 一键下载 Noto Sans SC 到 `backend/assets/fonts/`（不入库），报错信息直接列出这三条出路。**更正**：我曾在仓库里放了一个名为 `NotoSansCJK-Bold.ttc` 的文件当作兜底字体，实际它只有 6,253 个拉丁/IPA 字形，真实出片时中文全是 □□□ —— 该文件已删除，并新增「豆腐块检测」（`renderer.font_renders_cjk`，把汉字与 U+E000 的渲染结果比对）到测试里，这类字体再也过不了测试。

### 配音（TTS）：升级 edge-tts + 离线 Piper 兜底 + 失败原因可见

生成的视频没声音，本质是配音链全挂后静默降级为静音占位：项目原锁定 `edge-tts==6.1.12`，与微软 2026 年的 `Sec-MS-GEC v2` 鉴权不匹配（7.3.0 起才支持），且旧代码把异常吞掉了。现升级到 7.4.3，降级链为 **商业网关 → edge-tts → Piper（离线、MIT、免费） → 静音**，每一步失败原因写入 `qc.tts.error/attempts` 并在前端展示；新增 `GET /api/tts/status`、`POST /api/tts/test` 诊断接口，`TTS_REQUIRE_REAL=1` 可让任务失败退额度而不是产出哑视频。详见 `DEPLOYMENT.md` 末节。

### 运营管理端（独立 Python 后台）

`backend/app/admin_console.py` 提供挂在 `/admin` 的服务端渲染后台（纯 Python，不参与前端构建）：概览统计与近 7 天趋势、用户搜索与人工补扣额度、订单/任务列表（含失败原因与配音渠道）、兑换码批量生成、TTS/审核系统状态。登录用 `ADMIN_EMAILS` 白名单邮箱（先在用户端注册），会话为 HttpOnly + SameSite=Lax Cookie。前端仅有一层透明代理 `frontend/app/admin/[[...path]]/route.ts`。详见 `DEPLOYMENT.md`「运营管理端」一节。

### 运营管理端二期：导出 / 退款补单 / 重跑删除 / 封禁 / 渠道统计

- **CSV 导出**：用户、订单、任务、兑换码、渠道统计，带 UTF-8 BOM，跟随页面筛选条件。
- **订单**：`pending` 可**补单**（标记 paid + 加额度，原子防重复）、`paid` 可**退款**（扣回赠送额度，上限为当前余额，不会扣成负）。
- **任务**：**重跑**（不扣额度，`user_id` 传 None 避免失败误退款）、**删除**（记录 + 视频文件）。
- **用户封禁**：立即生效（已签发令牌 403、登录拒绝），管理员之间不能互相封禁。
- **渠道统计**：按支付渠道与套餐聚合订单/已支付/退款/收入。
- **操作审计**：新表 `admin_actions` 记录全部写操作，在「系统状态」页展示。

详见 `DEPLOYMENT.md`「运营管理端：CSV 导出 / 退款补单 / …」一节。

### 积分规则可配置 + 用户积分可直接设置

- 管理端 `/admin/credits`：全局默认价、按风格定价、按创作模式定价，优先级 **模式 > 风格 > 默认**，0 表示免费，范围 0~1000，存 `app_settings` 表、改完即刻生效。
- 用户页每行支持「增减」与「设为」两种积分操作，均不可为负并写入 `admin_actions`。
- `/api/generate` 与 `/api/generate/batch` 按实际单价扣费（批量 = 条数 × 单价），余额不足返回 402 并给出具体数字；**任务失败按实际单价退款**，不会"扣 5 退 1"。
- `/api/styles` 每个风格带 `credits`，用户端风格卡片显示「X 积分/条」。

详见 `DEPLOYMENT.md`「积分规则与用户积分设置」。

### 对话规则 + 兑换码规则

- **对话规则**（管理端 `/admin/dialog`）：口播语气、投放平台、单条字数上限、结尾行动号召、表述规范词、附加要求，保存后直接拼进 AI 扩写 prompt，并对生成结果做「超长截断 / 补 CTA / 表述词命中提示」。生成的提示通过 `/api/scripts/generate` 的 `rule_issues` 回传，前端在文案区列出，需人工确认。
- **兑换码规则**（管理端 `/admin/redeem`）：默认额度、默认可用次数、默认有效天数（0=长期）、码前缀、随机段长度（6~16）、每人最多可兑换数量（0=不限）；新建码自动套用默认值，兑换时按规则强校验，失败返回可读原因（如「每个账号最多可兑换 1 个兑换码，你已达到上限」），用户端充值面板会提示规则摘要。
- 两类规则同样存在 `app_settings` 表（`dialog.*` / `redeem.*`），保存即生效，写 `admin_actions` 审计。

> **边界**：`dialog.banned_phrases` 是**业务表述规范词**（广告法极限词、竞品名等），**不是内容安全审核**，系统不会用它冒充审核结果；政治/色情等合规判定仍只走专业审核服务。

### 稳定性与安全加固：卡死任务自愈 + 登录限速 + 成片签名访问

- **卡死任务自愈**：渲染进程被杀/容器重启会残留 `pending/running` 任务，过去会永久占满队列（所有人 429）且用户额度不退。现在任务渲染时每 60 秒写心跳，`db.reap_stale_tasks()` 在启动时、每次提交生成前自动清理超时任务（默认 30 分钟无心跳，`TASK_STALE_SECONDS` 可调），标记失败并**按实际扣除单价退款**；管理端「系统状态」新增卡死任务数与「清理卡死任务并退款」按钮（写审计）。
- **登录/兑换限速**（`app/security.py`）：`/api/auth/login`、`/admin/login` 同一账号+IP 10 分钟内失败 5 次锁定 10 分钟（429 + `Retry-After`），成功登录清零；`/api/redeem` 输错码 10 次锁定 10 分钟，兑换成功清零。进程内滑动窗口，多机部署需换 Redis/网关层限速。
- **成片访问鉴权**（`app/media_auth.py`）：`/api/tasks/{id}` 之前**无需登录**即可读状态与成片地址，`/storage/*` 是裸静态目录（拿到 URL 就能下载别人的视频）。现在任务接口要求登录且只能查自己的任务（管理员可查全部，越权统一返回 404 不暴露存在性），成片地址带 HMAC 时效签名（默认 6 小时，`MEDIA_SIGN_TTL_SECONDS` 可调），无签名/伪造/过期一律 403。

### 管理端 CSRF 防护 + 单用户队列配额

- **CSRF（`app/csrf.py`）**：运营管理端的每个 POST 表单自动注入隐藏 token（`GET` 页面下发 `admin_csrf` Cookie，双提交校验），token 缺失/不符一律 403 且不落库；登录、退出、退款、改规则等所有写操作都受保护。用户端 `/api/*` 走 Bearer Token，天然免疫 CSRF，不受影响。
- **单用户队列配额（`MAX_ACTIVE_TASKS_PER_USER`，默认 10）**：之前一个账号提交几十条就能占满全局队列，其他用户全部 429。现在按账号独立计数，超限返回「你同时排队的任务已达上限（N 条）…当前可再提交 M 条」，并提示等待而非盲目重试；全局队列上限保护保持不变。
- 顺手修了 Next 管理端代理只透传**一条** `Set-Cookie` 的问题（CSRF 与登录 Cookie 同时下发时会丢一个）。

### 安全加固二期：安全响应头 / RBAC / 2FA / 分级并发配额 / 视频删除 / 换背景色

- **安全响应头**：后端 `/admin` 与 `/api`、`/storage` 统一发 `X-Frame-Options: SAMEORIGIN`、`X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Permissions-Policy`；后台是纯服务端渲染（零 JS），额外下最紧的 CSP（`default-src 'none'` + `frame-ancestors 'self'` + `form-action 'self'`）。用户端 Next 也加了 XFO / nosniff / Referrer（不硬上 CSP，避免把框架打挂）。
- **RBAC 角色**：`ADMIN_ROLES="a@x.com:owner,b@x.com:ops,c@x.com:viewer"`，默认仍是 owner（兼容既有部署）。viewer 只读；ops 可做日常运营写操作，但不能退款/删除/封禁/重跑/改用户余额；owner 全部。
- **两步验证（TOTP）**：`/admin/security` 一键生成密钥，用 Google Authenticator / 1Password 等扫码或手输后确认启用，之后登录必须再填 6 位动态码（RFC 6238，纯标准库实现，±30s 容错）。`ADMIN_2FA_REQUIRED=1` 可强制所有管理员绑定，未绑定时只能停留在安全设置页。
- **分级并发配额**：`/admin/quota` 按「用户特效 > 最近已支付套餐 > 默认」取并发上限（1~200），改完即生效，满足「付费套餐给更高并发」的商业分层。
- **用户可删除自己的视频**：历史记录每条带「删除」按钮，调用 `DELETE /api/tasks/{id}`（只能删自己的、进行中的不允许删），同时清理成片与中间产物目录，释放磁盘。
- **换背景色**：用户端右上角「背景色」提供 墨黑 / 石墨 / 午夜蓝 / 深林绿 / **羊皮色（浅色）** 五套主题，写 localStorage 并在首屏脚本里恢复，刷新不闪。浅色主题不是简单反色：原先硬编码的输入框底色、危险色、遮罩/阴影全部收进 CSS 变量，羊皮色下把金色压深、正文换深墨，关键文字对比度均 ≥ 4.5:1。
- **限速可接 Redis**：配置 `REDIS_URL` 后登录/兑换限速自动改用 Redis 计数（多 worker / 多机共享），没装 `redis` 包或连不上时自动回退进程内存，不会因限速组件挂掉而拒绝正常请求。

### 工程质量护栏 + 项目内 AI Skills（本轮重构）

之前这个仓库最大的问题不是"写错了"，而是**没有任何自动护栏**：没有 CI、没有 lint、没有 lockfile，
回归全靠人记得跑命令；仓库里还混着 `.versions/`（旧版副本）和 `.metadata/`（外部文档工具的临时文件），
`grep` 会命中"已经不存在的实现"，排查问题时反复误导。

- **CI（`.github/workflows/ci.yml`）**：每次 push / PR 自动跑 ① 后端 `ruff check` ② `compileall` ③ 全量单测
  ④ 前端 `tsc --noEmit`。这四步都在分钟级，改坏了在 push 时就能看到红叉，而不是等用户在浏览器里点出来。
- **Ruff 规则集（`backend/pyproject.toml`）**：只开"一定能判对"的 `E4/E7/E9/F/I`（未定义名、未用导入/变量、重复定义、导入顺序），
  **刻意不开启风格类规则** —— 这个仓库是多人多轮迭代出来的，一次性重排会产生几千行无意义 diff，把真正的修改淹掉。
  首轮跑出 65 个真实问题（25 个未用导入、6 个未用变量、5 个空 f-string 等），已清零；其中 4 个"未用变量"被改成**真断言**
  （例如"CSRF 被拒后余额不能变"），而不是简单删掉。
- **可复现依赖**：补上 `frontend/package-lock.json`，CI 用 `npm ci`。之前没有 lockfile，每次装出来的依赖树可能不同。
- **清理死代码**：删除 `.versions/`（28 个旧版文件）、`.metadata/`（23 个临时文件）、零引用的 `ExtractPanel.tsx`（它还有一份漏鉴权的 `/api/extract` 调用）。
- **项目内 AI Skills（`.claude/skills/`）**：按 [anthropics/skills](https://github.com/anthropics/skills) 规范装入
  `webapp-testing`（Playwright 驱动本地前后端做真实浏览器验收）与 `frontend-design`（前端视觉基线，Apache-2.0，许可文件随附），
  并自研 `project-code-review`（四视角评审 + 三条红线 + 提交与验证规范）。详见 `.claude/skills/README.md`。
- **本轮由此发现并修掉的两个 P1**：
  1. `/api/extract` **匿名可用** —— 任何人能让我们的服务器出站去抓第三方页面（免费代理 / 出口 IP 被封 / SSRF 探测面）。
     现在要求登录，并新增**结构化护栏** `test_api_auth_coverage.py`：遍历所有 `/api` 写方法检查依赖树里有没有 `get_current_user`，
     白名单只允许「注册 / 登录 / 支付回调」三个。故意去掉鉴权会让测试立刻变红（已验证）。
  2. **渲染阻塞事件循环** —— `pipeline` 是 `async def`，但逐帧 Pillow 绘制、FFmpeg 编码、音频拼接、ASR 对齐全是同步阻塞调用，
     一条视频渲染期间整个 API 都被冻住（健康检查、登录、状态轮询全排队）。现在统一 `await asyncio.to_thread(...)`，
     并新增 `test_pipeline_nonblocking.py`：渲染期间心跳协程必须继续推进、渲染线程名必须 ≠ 主线程。
     退回同步写法两条断言会立刻失败（已验证）。

> 完整评审报告（四个视角、P0/P1/P2 分级、证据到行号、下一轮顺序）见 `docs/CODE_REVIEW_2026-12-31.md`。
> 如实说明：那四遍评审是**同一个模型**分四次独立跑完，不是四个不同厂商的模型交叉打分；
> 多模型交叉评审需要额外的模型接口凭证，价值在于模型偏差不同、能多抓长尾问题。

### 视频风格重构：从"能出画面"到"看起来像成品"（本轮）

之前的风格效果不好，原因很具体，不是"配色不好看"：

1. **标题被压成一行**、字号写死 —— 文案稍长就直接冲出画面或被裁掉，这是最伤的一处；
2. **字幕是裸文字**贴在画面上，浅色底 / 复杂素材上根本读不清；
3. **卡片是纯色块**，没有投影、没有层级、没有视觉锚点；
4. **背景只有线性渐变**，画面扁平，且每帧都重算一遍（慢）；
5. 知识图解风的元素坐标是写死的绝对值，且中部大片空白。

现在统一成一套排版规则（`renderer.py` 顶部有完整说明）：

- **自动换行 + 自适应字号**：标题从风格字号往下试（最低 62%），在 `title_lines_max` 行内排进安全区；
  真排不下才用省略号收尾 —— 中文没有空格，所以按像素逐字累加折行，不是按空格切词。
- **高亮词单独成行做胶囊**，不再把一行顶到爆；卡片风格与无卡片风格用不同的底色/字色处理。
- **字幕胶囊**：圆角底 + 逐词高亮，超过安全宽度自动折两行；浅色主题自动换成白底 + 细描边。
- **卡片投影**：单独一层画阴影再高斯模糊（此前用"多层扩散"，在浅色底上会叠出一圈硬黑边）。
- **背景升级**：渐变 + 径向暗角 + 中心柔光，并按 `(风格, 分辨率)` **缓存**，逐帧只做裁切（顺带解决性能）。
- **无卡片风格（大字快闪）**：正文 + 投影 + 描边三层，纯黑底与浅色素材上都锐利。
- **知识图解风**：元素坐标改成按画幅比例（换分辨率不错位）、点阵底纹填充留白、手机框改成「状态条 + 占位屏幕 + 底部 dock」、字幕条加高亮竖线与垂直居中。

自测与回归：`backend/tests/test_font_resolution.py`（含豆腐块检测）、`test_multiline_regression.py`（排版探针）、
重新生成的风格缩略图 `frontend/public/style_previews/*.png` 就是**用新代码真实渲染**出来的画面，不是手绘占位图。

> 如实说明：这仍是 Pillow 逐帧绘制的实现，表达力上限就在这里（没有矢量、没有复杂缓动、没有滤镜）。
> 再往上要换成 Remotion / Skia 这类渲染层，数据结构与风格注册机制可以原样复用。

### 渲染 worker 化：渲染不再占着 API 进程（本轮）

之前渲染跑在 API 进程的 `BackgroundTasks` 里 —— 一条视频把 CPU 吃满，登录/健康检查/状态轮询一起变慢，
而且任务只活在那个进程里，加机器没意义、重启就丢。

现在拆成"API 只入队 + 独立 worker 执行"：

- **入队**：`WORKER_MODE=process` 时，`/api/generate` 只把任务写成 `task_states(pending, payload_json)` 就返回；
- **领取**：`python -m app.render_worker` 用 `db.claim_next_task()` 原子领取（`BEGIN IMMEDIATE` 拿写锁，
  多 worker 并发不会领到同一条 —— 测试里 20 条任务 × 4 线程验证），再执行 `pipeline.run_pipeline`；
- **自愈**：worker 被 kill，任务停在 `running`；心跳超时（默认 30 分钟）后 `reap_stale_tasks()` 标失败并按单价退款；
- **扩容**：`docker compose --profile worker up -d --scale render-worker=3`（一个 worker 串行处理，扩副本而不是开线程）；
- **回滚**：去掉 `WORKER_MODE` 即回到 inline（改造前的行为），且 inline 不写 payload，worker 也领不走（有测试守着）。

`/api/system/status` 现在会返回 `worker_mode` 与 `render_queue`（pending/running/done/failed 计数），排障时先看这里。
详细部署/回滚步骤见 `DEPLOYMENT.md`「渲染 worker 化」一节。

> 如实说明：队列直接用 SQLite 实现，没有引入 Redis/RQ（少一个中间件少一处故障点，单机够用）。
> 沙盒只验证了单 worker 全链路与线程级并发领取；多容器真实压测还没做，扩到多机建议换 Redis。

### 拆巨型文件：`main.py` 1143 行 → 装配 + 7 个路由模块（本轮）

`backend/app/main.py` 之前是 1143 行的单文件：中间件、异常处理、静态挂载、鉴权依赖、39 条路由全挤在
一起。改一个接口要在千行文件里上下翻，冲突率也高。本轮做了**纯机械拆分**，行为零变化：

| 拆分后 | 内容 | 行数 |
|---|---|---|
| `app/main.py` | 只管装配：配置校验、日志、request_id 中间件、500 处理器、CORS、`/storage` 签名挂载、安全头、`admin_console.mount`、注册路由 | 1143 → 180 |
| `app/deps.py` | `get_current_user` / `require_admin` / `ADMIN_EMAILS`（routers 与 main 都从这里取，避免循环依赖） | 47 |
| `app/routers/auth_routes.py` | 注册 / 登录 / 当前用户 | 108 |
| `app/routers/media.py` | 人像与场景素材上传、分享链接内容提取 | 164 |
| `app/routers/talking_head_routes.py` | 真人口播：能力探测 / 上传 / 计划 / 成片 / 删原片 | 253 |
| `app/routers/catalog.py` | 风格 / 模板 / 音色 / 创作模式 / 技能 / 脚本 / `/api/bootstrap` | 158 |
| `app/routers/billing.py` | 套餐 / 订单 / 支付宝回调 / mock_pay / 兑换码 / 用量 | 175 |
| `app/routers/generation.py` | 文案生成（单条 / 批量）、任务查询、历史、字幕下载、渲染分发与配额校验 | 380 |
| `app/routers/system.py` | 健康检查 / 系统与队列状态 / 配音自检 / 管理端统计 | 157 |

**怎么保证"零变化"**：拆分前先 dump 一份路由快照（39 条 `方法 + 路径 + 函数名`），拆完逐条比对
——多一条少一条都会红；`tests/test_routes_split.py` 把这份快照、模块归属、相对导入健全性一起钉住。

> **如实说明（这轮真实踩到的坑）**：路由函数体里原来写着 `from . import talking_head_service`，
> 在 `main.py` 里 `.` 指 `app`，搬进 `app/routers/` 之后 `.` 变成了 `app.routers` —— 一调用就 ImportError。
> **300 个测试全绿，没发现**，因为那些端点没有被逐个调用；是改完重启后用 curl 冒烟才暴露的。
> 所以补了 `tests/test_routes_split.py`：除了快照，还真的把零参/低参接口逐个调一遍，
> 并用 AST 检查 routers 包里每一条相对导入都能解析（把层级改回 `.` 会立刻变红）。
> 同一轮还发现另一个测试卫生问题：`test_p0_p1_p2.py` 往共享的 `main.app` 上注入 `/_test_500`
> 探针路由却没撤销，会污染后来的路由表断言，已改成 `try/finally` 里撤销。

拆分后 `app/admin_console.py`（1509 行）与 `app/db.py`（1000+ 行）仍是下一批候选，按同一套「先快照再动手」的方式继续。

### 可观测性：结构化日志 + request_id（本轮）

之前全靠 `print()` 和 uvicorn 默认访问日志：没有级别、没有请求关联，多进程时几路日志交错，
用户报障只能按时间戳猜。

- 生产默认**一行一个 JSON**（`ts/level/logger/msg/request_id/...`，异常带 `exc`），开发环境保留人眼可读格式；
- 每个请求都有 `request_id`（沿用调用方的 `X-Request-ID`，没有就生成），响应头回写；
  **500 响应体里也带 `request_id`** —— 用户贴这一句，日志里一搜就是那一次；
- 健康检查/静态资源不记访问日志，避免噪音淹掉真问题。

### 数据治理与可用性收口（本轮）

三件"能用但用起来别扭 / 跑久了会疼"的事：

1. **长视频不知道卡没卡死**：`task_states` 新增 `stage` 列，剪辑过程中逐步上报
   「读取视频信息 → 检测气口 → 语音识别 → 裁剪合成 → 质检」，前端任务卡片直接显示；
2. **字幕拿不到文本**：`GET /api/tasks/{id}/subtitles` 下载 SRT（鉴权 + 归属校验，
   没生成字幕时 404 并说明原因），前端用 blob 下载（`<a href>` 带不上 Authorization 头）；
3. **原片只进不出 + 失败记录无限堆积**：`DELETE /api/talking_head/source/{id}` 清理原片
   （正被排队/进行中任务使用时返回 409）；失败任务记录按 `HISTORY_RETENTION_DAYS`（默认 30 天）
   在启动时自动清理，成功任务永远不动；`generation_tasks` / `task_states` 补了两个索引，
   历史列表从「全表扫描 + 临时排序」变成走索引（`EXPLAIN QUERY PLAN` 有测试守着）。

### 真人口播「一键剪辑」：剪气口 + 自动字幕（本轮）

以前这个产品只会「给你一句话造一条视频」。现在多了一个入口：**你自己拍，我们只做剪辑**——
自动剪掉换气/静音（气口），并在有语音识别时自动生成、烧入字幕。前端顶栏多了一个「真人口播」页签。

- **入口**：`POST /api/talking_head/upload`（MP4/MOV/MKV/WebM，默认上限 500MB / 30 分钟）；
- **先看计划不扣额度**：`POST /api/talking_head/plan` 返回气口区间、保留片段、剪掉比例、字幕是否可用；
- **一键成片**：`POST /api/talking_head/render` 扣 1 次额度（可用管理端改价）→ 走**与文案生成同一条队列**
  （`kind=talking_head`，`WORKER_MODE=process` 时由独立 worker 执行）；
- **剪多狠**三档：保守（只剪 ≥400ms 停顿）/ 标准（≥180ms，默认）/ 激进（≥120ms），也可按毫秒逐项覆盖；
- **字幕接入只要两行**：`pip install faster-whisper` + `TALKING_HEAD_ASR_CMD='python /app/scripts/asr_words.py'`
  （样例脚本随仓库提供，支持 faster-whisper / FunASR，`--check` 可自检）；也支持内置 TinyASR。词级时间戳会**按剪切后的时间轴重映射**，
  剪掉的静音里的词直接丢弃；没有可用 ASR 时**不假装有字幕**，只在 `qc` 里说明原因；
- **中文字体保护**：烧字幕前先用 Pillow 真渲染校验字体能出中文（R6 的豆腐块教训），
  校验不过就**不烧字幕**，也不会把字体目录/字体名写死；
- **剪不空**：检测结果会把视频剪没时，自动退回整段保留（有单测守着）。
- **口癖剔除**（`fillers`，一键成片默认 `safe`）：剪掉"嗯/呃/啊"这类语气词；`standard` 再剪停顿旁的
  「那个/这个/就是」，`aggressive` 连「然后/其实/反正」一起剪。拉长的语气词不剪（带情绪、剪掉像卡帧），
  加完口癖剔除若只剩不到源片 30% 会**自动退回只剪气口**。需要语音识别提供词级时间戳，没有 ASR 时自动跳过并说明。

自检（在装着 FFmpeg 的机器上跑，会造一条带气口的样片走完整链路）：

```bash
cd backend && python scripts/verify_talking_head.py
```

> 如实说明：沙盒里装了 PyPI 的静态 FFmpeg（只在验证环境用，不进产线依赖）跑通了
> 静音检测→剪辑计划→真实裁切→烧字幕全链路（12.00s → 8.47s，字幕帧肉眼确认是清晰中文）；
> **真实 ASR 未验证**（沙盒无模型/原生库，字幕段是用 mock 的词级时间戳跑通的）。
> 完整调研（auto-editor / FunASR / FunClip / faster-whisper 对比与取舍）见
> `docs/RESEARCH_TALKING_HEAD_2026-12-31.md`。
