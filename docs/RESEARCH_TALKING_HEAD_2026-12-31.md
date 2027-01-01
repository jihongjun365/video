# 真人口播「一键剪辑」调研与实现（2026-12-31）

> 需求原话：「增加一个真人口播的入口。实现自动一键剪辑，然后到 GitHub 上去找到自动去生成字幕、点出气口，然后就自动去点。」
>
> 拆成三条可执行的验收点：
> 1. **入口**：产品里能上传用户自己拍的视频（不是文案生成那套）；
> 2. **点出气口**：自动识别换气/静音并剪掉，不留手动拖时间轴的活；
> 3. **生成字幕**：自动出词级字幕并可烧进成片，剪切后时间轴要跟着变。
>
> 本文记录「找了哪些现成项目、为什么这么选、实际验证到什么程度」。

## 一、调研：GitHub 上已有的方案

用 GitHub Search API + PyPI JSON 逐个核对（星数与版本为 2026-12-31 当天数据）：

| 项目 | 星数 | 许可证 | 最新版本 | 能力 | 结论 |
|---|---|---|---|---|---|
| [WyattBlue/auto-editor](https://github.com/WyattBlue/auto-editor) | 6707 | Unlicense | 31.14.0（2026-12-30 发布） | 按音量/静音自动剪辑，`--margin` 控制气口余量，输出剪辑时间轴 | **最佳参照**。许可最宽松（公共领域），思路与我们一致：silencedetect → 保留片段 → 重排时间戳 |
| [modelscope/FunASR](https://github.com/modelscope/FunASR) | 21535 | MIT | — | 中文 ASR（Paraformer），词级时间戳 | 可选接入。体积大（模型数百 MB），适合有 GPU/够内存的部署 |
| [QwenAudio/SenseVoice](https://github.com/QwenAudio/SenseVoice) | 10047 | MIT | — | 多语种 ASR，速度快 | 可选接入，同样建议走外部命令钩子 |
| [SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper) | — | MIT | 1.2.1 | Whisper CTranslate2 实现，`word_timestamps=True` | 可选接入，CPU 上 small/medium 可用 |
| [modelscope/FunClip](https://github.com/modelscope/FunClip) | 6752 | MIT | — | 中文口播视频**自动剪辑+字幕**（FunASR + 静音切分） | 与本需求最贴近的完整方案，但依赖重（FunASR/模型下载）、以桌面 GUI 为主，不适合直接放进这个容器化后端 |
| [YaoFANGUK/video-subtitle-generator](https://github.com/YaoFANGUK/video-subtitle-generator) | 1216 | Apache-2.0 | — | 视频转字幕（Whisper） | 只做字幕，不做气口剪辑，能力不完整 |
| [OpenTalker/video-retalking](https://github.com/OpenTalker/video-retalking) | 7311 | Apache-2.0 | — | 口型重绘（改口型对齐新音轨） | **不在范围内**：需求是剪气口，不是改口型；且算力需求高 |
| VideoHighlighter 一类 | — | **AGPL-3.0** | — | 自动高光/切片 | **明确不采用**：AGPL 对商业闭源 SaaS 是许可风险 |

对照本项目已有能力：`asr_tinyasr.py`（Apache-2.0，离线，词级时间戳）+ `ffmpeg_export.py`（已封装 FFmpeg 调用）+ 渲染 worker 队列。

## 二、为什么最终**没有**把上面任何一个项目直接装进来

1. **依赖重量**：FunASR/FunClip 要拉模型 + 一整套 Python 依赖，镜像会从几百 MB 涨到数 GB；
   auto-editor 虽小（manylinux wheel ≈11 MB），但它自带一套完整 CLI/参数体系，
   直接当库用等于把"剪辑决策"交给第三方，出问题难定位。
2. **许可**：auto-editor 是 Unlicense（可直接依赖），但把第三方 CLI 塞进产线意味着
   后续每个版本升级都要回归测试它的行为；而我们要的只是"silencedetect → 保留片段"这一小段逻辑。
3. **可控性**：剪辑决策（留多大气口、多短的静音不剪、剪完剩一段要不要合并）是**产品参数**，
   运营会按内容风格来回调。这部分必须是我们自己的代码 + 自己的单测，不能是别人的 CLI 参数。
4. **字幕必须跟着剪切重排**：这是自研最容易做对、抄别人最容易做错的一环
   （词级时间戳要按保留片段重新映射，落在被剪静音里的词要丢弃）。

所以采用**"抄思路不抄实现"**：

- 气口检测：FFmpeg 原生 `silencedetect` 滤镜（不引依赖）；
- 剪辑计划：`backend/app/talking_head.py`（纯 Python，可单测）；
- 字幕：优先本项目已接入的 TinyASR；同时留 `TALKING_HEAD_ASR_CMD` 外部命令钩子，
  想上 FunASR / faster-whisper 不用改我们的代码，写个脚本即可；
- 烧字幕：FFmpeg `subtitles`（libass）滤镜 + 本项目自己的中文字体解析（`renderer.get_font_path`）。

## 三、实现结构

| 文件 | 职责 |
|---|---|
| `backend/app/talking_head.py` | **纯逻辑**：静音区间归一化/合并、剪辑计划（余量/阈值/边界/防剪空）、FFmpeg 命令与滤镜串、词级时间戳→SRT、剪切后时间轴重映射、三档参数预设与夹紧 |
| `backend/app/talking_head_service.py` | **I/O**：能力探测（ffmpeg/silencedetect/libass/中文字体/ASR）、探测源片、跑 silencedetect、抽 16k wav、跑 ASR、执行裁切、烧字幕后的像素自检 |
| `backend/app/pipeline.py` | `run_task(payload)` 统一入口（按 `kind` 分派）+ `run_talking_head()` 流水线 |
| `backend/app/main.py` | `GET /api/talking_head/capabilities`、`POST /api/talking_head/upload|plan|render` |
| `frontend/components/TalkingHeadPanel.tsx` | 「真人口播」页签：上传 → 看剪辑计划（不扣额度）→ 一键成片 → 轮询出片 |
| `backend/scripts/verify_talking_head.py` | **部署机自检**：造一条带气口的样片，跑完整链路并报数字 |

关键参数（可在请求里逐项覆盖，越界自动夹到边界并回显生效值）：

| 档位 | 剪掉的静音阈值 | 两侧余量 | silencedetect |
|---|---|---|---|
| gentle 保守 | ≥400ms | 220ms | `noise=-38dB d=0.50` |
| standard 标准（默认） | ≥180ms | 120ms | `noise=-35dB d=0.35` |
| aggressive 激进 | ≥120ms | 80ms | `noise=-30dB d=0.25` |

安全规则：**如果检测结果会把视频剪空，一律退回"整段保留"**（`plan_keep_segments` 有单测守着），
宁可这一条不出效果，也不能给用户一条 0 秒的成片。

## 四、沙盒里实际验证到什么程度

沙盒原本没有 FFmpeg。为了不只停留在"计划层"，我装了 PyPI 的 `imageio-ffmpeg`（静态 FFmpeg 9.0.2，仅在验证环境使用，**不进产物依赖**），于是能跑真实链路：

```
[1 FFmpeg 能力] PASS  ffmpeg=True silencedetect=True libass=True asr={'tinyasr': False, ...}
[2 生成样片] PASS  12.00s 1080x1920 fps=30.0
[3 静音检测] PASS  期望 [(3500, 5500), (8000, 10000)] / 实检 [(3499, 5500), (7999, 10000)]
[4 剪辑计划] PASS  保留 8.48s / 剪掉 29.3% 片段数=3
[5 真实裁切] PASS  成片 8.47s（源片 12.00s，计划 8.48s）
[6 字幕烧制] PASS  底部亮像素=16328（有字幕像素）
[7 中文字体] PASS  Noto Sans SC @ backend/assets/fonts
```

另外跑了一遍完整流水线 `pipeline.run_talking_head()`（真实 FFmpeg + 真实数据库）：
源片 12.00s → 成片 8.47s，`cut_count=2`，`plan.json`/`subtitles.srt` 落地，
`qc.talking_head.subtitle.render_check.appears_burned=true`，成片底部帧肉眼确认是**清晰的中文字幕**（不是方块）。

**未验证 / 需要你在服务器上确认的部分（如实说明）：**

1. **真实 ASR**：沙盒没有 TinyASR 原生库/模型，流水线里字幕那一段是把词级时间戳 mock 掉跑的。
   真实的"识别你的口播 → 出字幕"需要在服务器上启用 TinyASR 或配置 `TALKING_HEAD_ASR_CMD` 才成立。
2. **字幕字形**：本机装的 `imageio-ffmpeg` 构建的 libass 是精简实现，不给 `fontsdir` 时会画占位方块、
   且忽略 `force_style`。代码因此**强制**把项目解析到的中文字体目录交给 libass（`fontsdir`），
   实测这样才出正确中文。生产镜像用 `apt-get install fonts-noto-cjk` 更稳。
3. **横屏/4K/可变帧率素材**：只测了 1080×1920@30fps。重编码参数固定 crf20/veryfast；
   超长素材（>30 分钟）默认拒绝，见 `TALKING_HEAD_MAX_DURATION_S`。
4. **多容器并发**：真人口播走的就是渲染队列，worker 化对它是生效的，但多 worker 压测仍未做（与 R8 同一结论）。

## 五、后续可选增强

- ~~外部 ASR 钩子接 faster-whisper~~ **已提供样例脚本** `backend/scripts/asr_words.py`
  （支持 faster-whisper / FunASR，`--check` 自检；`pip install faster-whisper` + 一行环境变量即可接上）；
- 剪辑计划可视化（在时间轴上画出气口条），现在只给数字；
- 口癖词（"嗯/这个/那个"）剔除：需要 ASR 词表 + 词表匹配，做法与气口类似；
- 多语言字幕样式（行数/字号/安全区）做成管理端可配置。
