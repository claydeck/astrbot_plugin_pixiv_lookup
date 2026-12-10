"""面向 QQ 的作品信息格式化。"""

from __future__ import annotations

from urllib.parse import urlsplit

from .exceptions import ImageLinkError, MetadataError
from .image_proxy import rewrite_image_url
from .models import Artwork


def _required_proxy_link(source_url: str, label: str) -> str:
    error_message = f"敏感作品{label}反代地址缺失或无效"
    try:
        url = rewrite_image_url(source_url, "i.pixiv.re")
    except MetadataError as exc:
        raise ImageLinkError(error_message) from exc
    if not urlsplit(url).path.strip("/") or any(char.isspace() for char in source_url):
        raise ImageLinkError(error_message)
    return url


def format_artwork_info(
    artwork: Artwork,
    actual_search: str,
    page_index: int = 1,
    *,
    link_only: bool = False,
) -> str:
    """输出作品信息及当前页面的链接，纯链接模式要求原图和缩略图地址。"""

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
    urls = artwork.pages[page_index - 1].urls if 1 <= page_index <= len(artwork.pages) else {}
    original_url = urls.get("original", "")
    if link_only:
        original_link = _required_proxy_link(original_url, "原图")
        thumbnail_link = _required_proxy_link(urls.get("square_medium", ""), "缩略图")
        lines.append(f"缩略图地址：{thumbnail_link}")
        lines.append(f"原图地址：{original_link}")
        return "\n".join(lines)

    try:
        image_url = rewrite_image_url(original_url, "i.pixiv.re")
    except MetadataError:
        image_url = ""
    if image_url:
        lines.append(f"图片地址：{image_url}")
    return "\n".join(lines)
