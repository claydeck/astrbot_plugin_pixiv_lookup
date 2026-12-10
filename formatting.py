"""面向 QQ 的作品信息格式化。"""

from __future__ import annotations

from urllib.parse import urlsplit

from .exceptions import MetadataError, OriginalProxyError
from .image_proxy import rewrite_image_url
from .models import Artwork


def format_artwork_info(
    artwork: Artwork,
    actual_search: str,
    page_index: int = 1,
    *,
    require_original_url: bool = False,
) -> str:
    """输出精简作品信息及当前页面的 i.pixiv.re 原图地址。"""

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
    original_url = ""
    if 1 <= page_index <= len(artwork.pages):
        original_url = artwork.pages[page_index - 1].urls.get("original", "")
    try:
        image_url = rewrite_image_url(original_url, "i.pixiv.re")
    except MetadataError as exc:
        if require_original_url:
            raise OriginalProxyError("敏感作品原图反代地址缺失或无效") from exc
        image_url = ""
    if require_original_url and (
        not urlsplit(image_url).path.strip("/") or any(char.isspace() for char in original_url)
    ):
        raise OriginalProxyError("敏感作品原图反代地址无效")
    if image_url:
        lines.append(f"图片地址：{image_url}")
    return "\n".join(lines)
