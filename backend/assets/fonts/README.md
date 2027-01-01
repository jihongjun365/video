# 中文字体放这里（默认不入库）

渲染层（`app/renderer.py` / `app/hyperframes_renderer.py`）必须有真实 CJK 字体才能画出中文。
本目录是"自备字体"的存放位置，`.gitignore` 已忽略 `*.ttf / *.ttc / *.otf`：字体文件 10MB+，
不适合进版本库。

## 三条获取途径（任选其一）

| 方式 | 命令 / 配置 | 适用场景 |
|---|---|---|
| 装系统字体 | `apt-get install -y fonts-noto-cjk` | 生产镜像（`backend/Dockerfile` 已默认安装） |
| 指定路径 | `export CJK_FONT_PATH=/path/to/你的中文字体.ttf` | 已有企业授权字体，想统一替换 |
| 跑获取脚本 | `cd backend && python scripts/fetch_cjk_font.py` | 开发机 / CI / 精简容器 |

脚本会从 npm registry 拉 Noto Sans SC（SIL OFL 1.1）的 Bold + Medium 两个字重到这里，
并用 `renderer.font_renders_cjk()` 当场校验"能不能真的画出中文"，不是只看文件存不存在。

## 解析优先级

1. 环境变量 `CJK_FONT_PATH`（最高，显式指定就当它是对的）；
2. 系统字体（Debian `fonts-noto-cjk`、文泉驿、macOS 苹方）；
3. 本目录下文件名含 `bold/700/heavy/black`（标题字重）与 `regular/400/medium/500`（正文字重）的字体；
4. 全都没有 → 抛错并给出上面三条出路的原文提示。

## 一段真实踩过的坑（留着当教训）

曾经这里放了一个取名 `NotoSansCJK-Bold.ttc`、实际只有 6,253 个拉丁/IPA 字形的字体文件。
它能被 Pillow 加载、能测出宽度、也能"画出东西"——所以当时的测试（测量>0 + 画布被改动）全绿，
但真实出片时中文全是 □□□。现在 `tests/test_font_resolution.py` 用
「汉字渲染结果 vs U+E000（几乎不可能被收录的私用区码位）渲染结果」比对来判定豆腐块，
DejaVu 这类无中文字形会被明确判为不合格。

## 许可

从脚本获取的 Noto Sans SC 为 **SIL Open Font License 1.1**，允许随软件再分发，
要求保留版权与许可声明、不得单独售卖字体本身。若替换为其他字体，请自行确认许可允许商用与再分发。
