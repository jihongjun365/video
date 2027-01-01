"""
分享链接内容提取 —— 支持抖音（已实现）/ 快手 / 微信视频号（接口预留）。

【技术原理，已通过搜索核实为真实存在的公开方法，非编造】
抖音：短链接(v.douyin.com)重定向 → 从真实URL里提取video_id
      → 请求 iesdouyin 分享页(不需要登录/Cookie) → 从页面内嵌的 _ROUTER_DATA
      JSON里拿到视频描述(文案)和无水印播放地址(把 playwm 换成 play)。
      这是多个独立开源项目（如 free-video-downloader、douyin-parse 等）
      长期采用的同一套原理，相对成熟稳定。

【如实说明：务必读完再使用】
1. 这是非官方逆向出来的方法，不受平台任何保障，抖音随时可能调整页面结构或
   加风控导致失效。生产环境建议：
   a) 做好异常捕获和降级提示（本模块已做）
   b) 定期检查是否失效，关注开源社区（如 Evil0ctal/Douyin_TikTok_Download_API）
      的更新动态，而不是假设这段代码能一直工作
   c) 控制请求频率，避免被平台识别为爬虫封禁IP
2. 快手(Kuaishou)和微信视频号(Channels)的解析，作者没有找到同等可靠、
   长期稳定的公开方法，本模块只预留了接口（extract_kuaishou/extract_channels），
   抛出 NotImplementedError，没有编造未经验证的接口实现——这是刻意的选择，
   不是遗漏。如果你有可靠的技术方案，可以把具体实现填进这两个函数。
3. 合规风险：提取到的文案和视频内容版权属于原作者，"模仿爆款视频"应该理解为
   学习其结构/节奏/话术套路，用于自己的原创内容，而不是直接拿别人的文案和
   视频换皮发布——这涉及侵权风险，请在产品里对用户做好相应提示。
4. 本模块里实际发起网络请求的部分，在作者当前所在的沙盒环境里无法联网测试
   （沙盒没有通用公网访问权限），只对"HTML解析逻辑"本身做了单元测试（用构造的
   模拟HTML验证正则+JSON解析没有bug），没有验证"真的请求到抖音服务器拿到数据"
   这条路径。部署后请先用一条你自己发的真实抖音链接测试一遍。
"""
import json
import re

import requests

SHARE_URL_PATTERN = re.compile(r"https?://[\w\-./]+")


def detect_platform(share_text: str) -> tuple[str | None, str | None]:
    """从分享文案里提取URL并识别平台，返回 (platform, url) 或 (None, None)"""
    match = SHARE_URL_PATTERN.search(share_text)
    if not match:
        return None, None
    url = match.group(0)
    if "douyin.com" in url:
        return "douyin", url
    if "kuaishou.com" in url:
        return "kuaishou", url
    if "channels.weixin.qq.com" in url:
        return "channels", url
    return None, url


def extract_douyin(share_url: str) -> dict:
    """
    抖音分享链接提取，返回 {"platform", "caption", "video_url", "cover_url"}

    原理见模块顶部说明：短链接重定向拿video_id -> 请求分享页 -> 解析内嵌JSON
    """
    session = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"}

    # ① 跟随重定向，拿到带 video_id 的真实URL
    resp = session.get(share_url, headers=headers, allow_redirects=True, timeout=10)
    real_url = resp.url
    video_id_match = re.search(r"/(?:video|note)/(\d+)", real_url)
    if not video_id_match:
        raise ValueError(f"未能从重定向后的URL中提取video_id: {real_url}")
    video_id = video_id_match.group(1)

    # ② 请求分享页，解析内嵌的 _ROUTER_DATA JSON
    share_page_url = f"https://www.iesdouyin.com/share/video/{video_id}/"
    page_resp = session.get(share_page_url, headers=headers, timeout=10)
    data = parse_router_data(page_resp.text, video_id)
    return data


def parse_router_data(html: str, video_id: str) -> dict:
    """
    从分享页HTML里解析出视频信息。单独拆成函数是为了可以用构造的模拟HTML做单元测试，
    不需要真的发网络请求也能验证解析逻辑本身没有bug。
    """
    router_match = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", html, re.S)
    if not router_match:
        raise ValueError("未在页面中找到 _ROUTER_DATA，页面结构可能已变化（见模块顶部说明①）")

    router_data = json.loads(router_match.group(1))
    loader_data = router_data.get("loaderData", {})

    # loaderData 的 key 形如 "video_(id)/page"，不同抖音版本可能略有差异，做一次模糊匹配
    page_key = next((k for k in loader_data if "video" in k and "page" in k), None)
    if not page_key:
        raise ValueError("未能定位到视频详情数据节点，页面结构可能已变化（见模块顶部说明①）")

    item = loader_data[page_key]["videoInfoRes"]["item_list"][0]
    caption = item.get("desc", "")
    play_addr = item["video"]["play_addr"]["url_list"][0]
    no_watermark_url = play_addr.replace("playwm", "play")  # 去水印的经典做法
    cover_url = item.get("video", {}).get("cover", {}).get("url_list", [None])[0]

    return {
        "platform": "douyin",
        "caption": caption,
        "video_url": no_watermark_url,
        "cover_url": cover_url,
        "video_id": video_id,
    }


def extract_kuaishou(share_url: str) -> dict:
    """
    快手链接解析 —— 目前只实现到"确认链接能被识别、提取出photoId"这一步，
    不保证能真正拿到文案和视频地址（如实说明见下）。

    【已核实、有把握的部分】
    快手分享链接（k.kwai.com短链接 或 live.kuaishou.com/u/{userId}/{photoId}）
    重定向后能从URL路径里提取到 photoId，这一步和抖音提取video_id的原理一致，
    有多个独立资料源证实这个模式。

    【没有把握、刻意不编造的部分】
    快手页面用什么JSON结构承载视频描述和播放地址，公开资料里没有给出
    像抖音 `_ROUTER_DATA` 那样明确、可验证的字段名，只是笼统提到"能解析出
    文案/视频地址"。为避免写一个看起来能跑、实际拿不到正确数据的解析函数，
    这里只尝试了几个最常见的前端状态管理候选变量名(__APOLLO_STATE__等)，
    一旦都不匹配就明确抛出"页面结构未识别"的错误，不会返回猜测或空值伪装成功。
    如果你能拿到一个真实快手分享页面的HTML源码发给我，我可以直接分析出
    准确的字段路径，把这个函数补完整。
    """
    import requests as _requests

    session = _requests.Session()
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"}
    resp = session.get(share_url, headers=headers, allow_redirects=True, timeout=10)
    real_url = resp.url

    photo_id_match = re.search(r"/(?:u/[^/]+/|photo/)([\w-]+)", real_url)
    if not photo_id_match:
        raise ValueError(f"未能从快手重定向后的URL中提取photoId: {real_url}")

    for candidate_key in ["window.__APOLLO_STATE__", "window.__INITIAL_STATE__"]:
        pattern = re.compile(re.escape(candidate_key) + r"\s*=\s*(\{.*?\})\s*;?\s*</script>", re.S)
        match = pattern.search(resp.text)
        if match:
            raise NotImplementedError(
                f"检测到页面里存在 {candidate_key} 数据块，但其内部字段结构未经验证，"
                f"为避免返回错误数据这里主动中止解析。请把这个页面的完整HTML发给我，"
                f"我会据此补完 {candidate_key} 的具体字段解析路径。"
            )

    raise NotImplementedError(
        f"已提取到 photoId={photo_id_match.group(1)}，但未能在页面中识别出已知的数据结构，"
        "快手页面结构可能已更新。无法继续解析文案和视频地址，不会返回猜测数据。"
    )


def extract_channels(share_url: str) -> dict:
    raise NotImplementedError(
        "微信视频号链接解析暂未实现：视频号的分享链接结构和抖音差异较大，"
        "且作者没有找到可靠的公开解析方法，这里先如实留空。"
    )


def extract_from_share_text(share_text: str) -> dict:
    """统一入口：识别平台并路由到对应解析函数"""
    platform, url = detect_platform(share_text)
    if not platform:
        raise ValueError("未能从文本中识别出抖音/快手/视频号的链接")

    if platform == "douyin":
        return extract_douyin(url)
    elif platform == "kuaishou":
        return extract_kuaishou(url)
    elif platform == "channels":
        return extract_channels(url)
    raise ValueError(f"暂不支持的平台: {platform}")


# ---------------- P1：爆款文案结构拆解（纯本地启发式，不联网、不伪造 AI 分析） ----------------

CTA_KEYWORDS = ("收藏", "关注", "评论", "私信", "领取", "点赞", "转发", "下单", "链接", "试试", "告诉我")


def analyze_caption_structure(caption: str) -> dict:
    """
    把提取到的文案拆成「开场钩子 / 要点 / 行动号召」结构，供用户学习话术节奏后
    改写为原创脚本。

    【如实说明】
    这是基于分句与关键词的确定性启发式拆解，不是 LLM 语义分析，因此明确返回
    is_heuristic=True 与 originality_notice；不承诺"一键仿写爆款"，也不鼓励搬运原文。
    """
    import re

    clean = (caption or "").strip()
    if not clean:
        return {
            "hook": "", "points": [], "cta": "", "sentence_count": 0,
            "is_heuristic": True,
            "originality_notice": "文案为空，无法拆解；请仅参考结构节奏，使用自己的原创表达。",
        }

    sentences = [s.strip() for s in re.split(r"[。！？!?\n；;]+", clean) if s.strip()]
    hook = sentences[0][:60] if sentences else clean[:60]
    cta = ""
    if sentences and any(k in sentences[-1] for k in CTA_KEYWORDS):
        cta = sentences[-1][:80]
    body = sentences[1:-1] if cta and len(sentences) > 2 else sentences[1:]
    points = [s[:60] for s in body[:6]]

    return {
        "hook": hook,
        "points": points,
        "cta": cta,
        "sentence_count": len(sentences),
        "is_heuristic": True,
        "originality_notice": "以上为本地规则拆解（非AI语义分析）；原视频文案版权归原作者，"
                              "请只借鉴结构与节奏，用你自己的真实信息写原创脚本，不要直接照搬。",
    }
