"""
素材上传（人像、场景图）与分享链接内容提取

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
import os
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from .. import (
    pipeline,
    portrait_matting,
    video_extract,
)
from ..deps import get_current_user
from ..schemas import (
    ExtractRequest,
    ExtractResponse,
    PortraitUploadResponse,
    SceneMediaUploadResponse,
)

router = APIRouter()


PORTRAIT_DIR = os.path.join(pipeline.STORAGE_DIR, "portraits")
os.makedirs(PORTRAIT_DIR, exist_ok=True)


@router.post("/api/upload_portrait", response_model=PortraitUploadResponse)
async def upload_portrait(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """
    上传一张人像照片，尝试做RVM抠图。模型不可用时直接保存原图并返回
    matting_applied=False，不阻断流程——人像抠图是"锦上添花"，不是硬依赖。
    """
    portrait_id = uuid.uuid4().hex[:12]
    raw_path = os.path.join(PORTRAIT_DIR, f"{portrait_id}_raw.png")
    content = await file.read()
    with open(raw_path, "wb") as f:
        f.write(content)

    matted = portrait_matting.matte_portrait(raw_path)
    matting_applied = matted is not None
    if matted is None:
        from PIL import Image
        matted = Image.open(raw_path).convert("RGBA")  # 降级：直接用原图，不做抠图

    final_path = os.path.join(PORTRAIT_DIR, f"{portrait_id}.png")
    matted.save(final_path)
    return PortraitUploadResponse(portrait_id=portrait_id, matting_applied=matting_applied)


SCENE_MEDIA_DIR = os.path.join(pipeline.STORAGE_DIR, "scene_media")
os.makedirs(SCENE_MEDIA_DIR, exist_ok=True)



@router.post("/api/upload_scene_media", response_model=SceneMediaUploadResponse)
async def upload_scene_media(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """
    场景素材上传（对应截图"场景素材（选填）·0/10"）—— 对应"动效解说"模式用。

    【如实说明，现在只支持静态图片】截图里描述支持上传视频（单段MP4/MOV，
    最多30秒/50MB，自动静音），本次只实现了图片上传接入渲染背景这一部分，
    视频素材上传（含自动静音、按比例保留）没有做——这是明确的后续工作，
    不是本次假装做了。前端目前也只应该暴露"上传照片"的入口，不要放视频
    上传按钮误导用户，等视频支持做完再放开。
    """
    media_id = uuid.uuid4().hex[:12]
    path = os.path.join(SCENE_MEDIA_DIR, f"{media_id}.png")
    content = await file.read()
    import io

    from PIL import Image
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
    except Exception:
        raise HTTPException(status_code=400, detail="文件不是有效的图片格式")
    img.save(path)
    return SceneMediaUploadResponse(media_id=media_id, count_uploaded=1)


# ---------------------------------------------------------------- 真人口播一键剪辑
# 入口差异：文案生成是"给一句话，我们造一条视频"；真人口播是"用户自己拍，我们只剪气口+加字幕"。
# 因此这里不接文案、不接 TTS，参数只有源片 + 剪辑档位 + 是否烧字幕。
# 能力探测（FFmpeg / libass / ASR）与 I/O 都在 talking_head_service.py，纯逻辑在 talking_head.py。

@router.post("/api/extract", response_model=ExtractResponse)
def extract_video(req: ExtractRequest, current_user: dict = Depends(get_current_user)):
    """
    提取抖音/快手/视频号分享内容的文案+视频信息，并附带本地启发式结构拆解。

    需要登录：这个接口会让服务端出站去抓第三方页面，匿名可用等于给任何人一个
    "拿我们服务器 IP 去刷抖音"的免费代理，既耗资源也容易把我们自己的出口 IP 打脏。
    【如实说明】目前只实现了抖音，快手/视频号会返回 501，不是bug，
    见 video_extract.py 文件顶部说明。这类接口依赖对方平台页面结构，
    随时可能因平台调整而失效，失败时会返回明确的错误信息而不是假数据。
    """
    try:
        result = video_extract.extract_from_share_text(req.share_text)
        result["structure"] = video_extract.analyze_caption_structure(result.get("caption", ""))
        return ExtractResponse(**result)
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"提取失败: {e}")


