"""面向 QQ 的作品信息格式化。"""

from __future__ import annotations

from .exceptions import MetadataError
from .image_proxy import rewrite_image_url
from .models import Artwork, DownloadedImage


def format_artwork_info(
    artwork: Artwork,
    actual_search: str,
    image: DownloadedImage,
) -> str:
    """输出精简作品信息及可直接访问的 i.pixiv.re 图片地址。"""

    lines = [
        f"实际搜索：{actual_search}",
        f"作品：{artwork.title}",
        f"作品 ID：{artwork.illust_id}",
        f"作者：{artwork.author_name}",
    ]
    if artwork.tags:
        tag_text = "、".join(artwork.tags[:30])
        if len(tag_text) > 400:
            tag_text = tag_text[:397] + "..."
        lines.append(f"标签：{tag_text}")
    try:
        image_url = rewrite_image_url(image.source_url, "i.pixiv.re")
    except MetadataError:
        image_url = ""
    if image_url:
        lines.append(f"图片地址：{image_url}")
    return "\n".join(lines)
