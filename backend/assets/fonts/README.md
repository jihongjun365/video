# 自带字体说明

`NotoSansCJK-Bold.ttc`（子集，约 730 KB）是渲染层的中文兜底字体。

## 为什么放在仓库里

`app/renderer.py` 的 `FONT_CANDIDATES` 会先找系统字体（Debian `fonts-noto-cjk`、
文泉驿、macOS 苹方等）。但精简容器、CI、开发机经常一个中文字体都没有，此时
渲染会直接抛「未找到可用的中文字体」。所以这里放一份自带字体作为**最后一级兜底**：

1. 系统字体命中 → 用它（不改变已部署环境的观感）；
2. 都没命中 → 用本文件；
3. 连本文件都缺失 → 抛错并明确提示是字体文件被裁剪了。

## 许可

- 字体：Noto Sans CJK SC Bold（Google / Adobe）
- 许可：SIL Open Font License 1.1（https://scripts.sil.org/OFL）
- OFL 允许与软件一起再分发，要求保留版权与许可声明、且不得单独售卖字体本身。

如需替换为其他字体（例如思源黑体完整版），保持文件名不变或在
`app/renderer.py` 的 `BUNDLED_FONT` 中改指向新文件即可。
