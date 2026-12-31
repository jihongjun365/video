"""下载一份可用的中文字体到 backend/assets/fonts/（不入库）。

为什么需要这个脚本：Pillow 渲染中文必须有真实 CJK 字体，而精简容器 / CI / 新开发机
经常一个中文字体都没有，渲染会直接失败（或被塞进一个只会画豆腐块的字体，更难发现）。

三种获得字体的方式（任选）：
  1. 装系统字体：`apt-get install -y fonts-noto-cjk`（生产 Dockerfile 已默认安装）；
  2. 设置环境变量 `CJK_FONT_PATH=/绝对路径/中文字体.ttf`；
  3. 运行本脚本，从 npm registry 拉 Noto Sans SC（SIL OFL 1.1）到 `backend/assets/fonts/`。

用法（在 backend 目录下）：
    python scripts/fetch_cjk_font.py                # 默认下 Bold + Medium 两个字重
    python scripts/fetch_cjk_font.py --force        # 已存在也重新下载

下载源是 npm 上的 @expo-google-fonts/noto-sans-sc（Google Fonts 官方 Noto Sans SC 的静态切分）。
包比较大（约 50MB），但只解出需要的两个 TTF（各约 10MB）。
"""
import argparse
import os
import sys
import tarfile
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

NPM_LATEST = "https://registry.npmjs.org/@expo-google-fonts/noto-sans-sc/latest"

# 目标文件名 → npm 包内的路径
WANTED = {
    "NotoSansSC-700Bold.ttf": "package/700Bold/NotoSansSC_700Bold.ttf",
    "NotoSansSC-500Medium.ttf": "package/500Medium/NotoSansSC_500Medium.ttf",
}

FONT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")


def _tarball_url() -> str:
    import json

    with urllib.request.urlopen(NPM_LATEST, timeout=30) as resp:
        meta = json.load(resp)
    return meta["dist"]["tarball"]


def main() -> int:
    parser = argparse.ArgumentParser(description="下载 Noto Sans SC 到 backend/assets/fonts/")
    parser.add_argument("--force", action="store_true", help="已存在也重新下载")
    args = parser.parse_args()

    os.makedirs(FONT_DIR, exist_ok=True)
    missing = {
        target: member for target, member in WANTED.items()
        if args.force or not os.path.exists(os.path.join(FONT_DIR, target))
    }
    if not missing:
        print("字体已存在，无需下载：", ", ".join(WANTED))
        return 0

    url = _tarball_url()
    print(f"下载字体包：{url}")
    with tempfile.NamedTemporaryFile(suffix=".tgz", delete=False) as tmp:
        with urllib.request.urlopen(url, timeout=120) as resp:
            tmp.write(resp.read())
        tmp_path = tmp.name
    print(f"已下载 {os.path.getsize(tmp_path) // 1024 // 1024} MB，开始解出字体…")

    try:
        with tarfile.open(tmp_path, "r:gz") as tar:
            for target, member in missing.items():
                fileobj = tar.extractfile(member)
                if fileobj is None:
                    print(f"!! 包内找不到 {member}", file=sys.stderr)
                    continue
                out_path = os.path.join(FONT_DIR, target)
                with open(out_path, "wb") as fh:
                    fh.write(fileobj.read())
                print(f"已写入 {out_path}（{os.path.getsize(out_path) // 1024 // 1024} MB）")
    finally:
        os.unlink(tmp_path)

    # 立刻验证：真的能画出中文吗（不是豆腐块）
    from app.renderer import font_renders_cjk

    ok = True
    for target in WANTED:
        path = os.path.join(FONT_DIR, target)
        if not os.path.exists(path):
            continue
        good = font_renders_cjk(path)
        ok = ok and good
        print(f"{target}: {'✅ 中文字形正常' if good else '❌ 画不出中文（豆腐块）'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
