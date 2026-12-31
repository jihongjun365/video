"""
人像抠图（RobustVideoMatting, RVM）集成 —— 对应 PRD 第二章评估、第八章代码示例
落地成的真实可运行版本。

【环境能力的如实说明，请先读完】
这个模块里有两部分，验证情况完全不同：

① ONNX模型推理部分（matte_portrait函数的核心逻辑）
   作者本机（当前对话所在环境）没有GPU，也没有下载RVM的.onnx模型权重文件
   （无法联网下载），所以这部分代码【没有跑通真实推理】，只保证了：
   - 语法正确、调用方式符合RVM官方项目公开的输入输出接口约定
   - 模型文件不存在时能优雅降级（返回None），不会导致整条生成流程崩溃
   RVM的ONNX导出版本输入输出命名是官方项目(PeterL1n/RobustVideoMatting)
   长期稳定的约定（src/r1i~r4i/downsample_ratio输入，fgr/pha/r1o~r4o输出），
   但如果你下载的具体权重文件是第三方重新导出的，输入输出名字有差异，
   需要根据报错信息调整 _INPUT_NAMES / _OUTPUT_NAMES。
   模型下载：https://github.com/PeterL1n/RobustVideoMatting 的 Releases 页面，
   选择 rvm_mobilenetv3_fp32.onnx（体积小，CPU也能跑，速度一般）。

② 色调匹配与图层合成部分（tone_match_overlay / composite_portrait_on_background）
   这部分不依赖模型权重，纯PIL图像处理，已经在当前环境用真实图片测试过，
   确认能正常工作（见本次对话里的测试记录）。
"""
import os

from PIL import Image
import numpy as np

MODEL_PATH = os.environ.get("RVM_MODEL_PATH", os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "models", "rvm_mobilenetv3_fp32.onnx"
))

_session = None  # 懒加载缓存，避免每次调用都重新加载模型文件


def is_model_available() -> bool:
    return os.path.exists(MODEL_PATH)


def _load_session():
    global _session
    if _session is None:
        import onnxruntime as ort
        _session = ort.InferenceSession(MODEL_PATH, providers=["CPUExecutionProvider"])
    return _session


def matte_portrait(image_path: str) -> Image.Image | None:
    """
    对单张人像照片做抠图，返回RGBA的PIL图像（alpha通道=抠图mask）。
    模型不可用或推理出错时返回 None（调用方应该优雅降级，比如跳过人像层，
    而不是让整条生成流程失败——人像抠图应该是"锦上添花"，不是阻断性依赖）。
    """
    if not is_model_available():
        print(f"[portrait_matting] 模型文件不存在: {MODEL_PATH}，跳过人像抠图")
        return None

    try:
        session = _load_session()
        img = Image.open(image_path).convert("RGB")
        orig_size = img.size

        # RVM推荐下采样比例做推理以提速，这里固定一个保守值，具体数值需要结合
        # 实际模型文件和图片分辨率调优
        downsample_ratio = np.array([0.25], dtype=np.float32)

        src = np.array(img).astype(np.float32) / 255.0
        src = src.transpose(2, 0, 1)[None, ...]  # HWC -> NCHW

        # RVM是循环网络，需要维护上一帧的隐藏状态；单张图片推理时用全零初始状态
        zero_state = np.zeros((1, 1, 1, 1), dtype=np.float32)

        inputs = {
            "src": src,
            "r1i": zero_state, "r2i": zero_state, "r3i": zero_state, "r4i": zero_state,
            "downsample_ratio": downsample_ratio,
        }
        outputs = session.run(None, inputs)
        fgr, pha = outputs[0], outputs[1]  # 前景RGB、alpha蒙版

        fgr_img = (fgr[0].transpose(1, 2, 0) * 255).clip(0, 255).astype(np.uint8)
        pha_img = (pha[0, 0] * 255).clip(0, 255).astype(np.uint8)

        rgba = np.dstack([fgr_img, pha_img])
        result = Image.fromarray(rgba, mode="RGBA").resize(orig_size)
        return result
    except Exception as e:
        print(f"[portrait_matting] 推理失败，跳过人像抠图: {e}")
        return None


def tone_match_overlay(portrait_rgba: Image.Image, overlay_rgb: tuple[int, int, int], strength: float = 0.12) -> Image.Image:
    """
    色调匹配：给人像图层叠加一层背景主色调的半透明色层，降低"贴图感"。
    对应 PRD 第八章 3.3 节的 match_tone_to_background 思路，这里是真实可运行并测试过的版本。
    不依赖模型权重，纯PIL处理。
    """
    overlay = Image.new("RGBA", portrait_rgba.size, overlay_rgb + (int(255 * strength),))
    # 只在人像本身不透明的区域叠加色调，避免给透明背景区域也染色
    base_alpha = portrait_rgba.split()[-1]
    composited = Image.alpha_composite(portrait_rgba.convert("RGBA"), overlay)
    composited.putalpha(base_alpha)  # 恢复原始alpha，保证抠图边缘不被overlay影响
    return composited


def composite_portrait_on_background(background: Image.Image, portrait_rgba: Image.Image, position: tuple[int, int]) -> Image.Image:
    """把人像图层贴到背景画面上，position是左上角坐标"""
    result = background.convert("RGBA")
    result.alpha_composite(portrait_rgba, position)
    return result
