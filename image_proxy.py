"""从白名单反代或 Pixiv 官方图片域名下载图片。"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .exceptions import ImageDownloadError, ImageTooLargeError, MetadataError
from .models import ArtworkPage, DownloadedImage

PIXIV_IMAGE_HOST = "i.pximg.net"
ALLOWED_PROXY_HOSTS = ("i.pixiv.re", "i.pixiv.nl")
ALLOWED_SOURCE_HOSTS = frozenset((PIXIV_IMAGE_HOST, *ALLOWED_PROXY_HOSTS))
MAX_IMAGE_BYTES = 50 * 1024 * 1024
QUALITY_FALLBACKS: dict[str, tuple[str, ...]] = {
    "original": ("original", "large", "medium", "square_medium"),
    "large": ("large", "medium", "square_medium"),
    "medium": ("medium", "square_medium"),
    "square_medium": ("square_medium",),
}


def proxy_order(primary: str) -> tuple[str, str]:
    """返回经过白名单校验的主、备反代顺序。"""

    normalized = primary.strip().casefold()
    if normalized not in ALLOWED_PROXY_HOSTS:
        normalized = ALLOWED_PROXY_HOSTS[0]
    backup = next(host for host in ALLOWED_PROXY_HOSTS if host != normalized)
    return normalized, backup


def rewrite_image_url(source_url: str, proxy_host: str) -> str:
    """只替换已知 Pixiv 图片主机，避免配置或 API 数据形成 SSRF。"""

    try:
        parsed = urlsplit(source_url)
        source_host = (parsed.hostname or "").casefold()
    except ValueError as exc:
        raise MetadataError("图片地址格式无效") from exc
    if parsed.scheme != "https" or source_host not in ALLOWED_SOURCE_HOSTS:
        raise MetadataError("图片地址不是允许的 Pixiv 图片主机")
    if proxy_host not in ALLOWED_SOURCE_HOSTS:
        raise MetadataError("图片下载主机不在允许列表中")
    return urlunsplit(("https", proxy_host, parsed.path, parsed.query, ""))


def quality_candidates(page: ArtworkPage, preferred: str) -> list[tuple[str, str]]:
    order = QUALITY_FALLBACKS.get(preferred, QUALITY_FALLBACKS["large"])
    return [(quality, page.urls[quality]) for quality in order if page.urls.get(quality)]


class PixivImageProxy:
    """按配置选择白名单主机，下载并校验图片。"""

    def __init__(self, primary_host: str, timeout: float, *, proxy_enabled: bool = True) -> None:
        self.hosts = proxy_order(primary_host) if proxy_enabled else (PIXIV_IMAGE_HOST,)
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def _download(self, url: str, quality: str, host: str) -> DownloadedImage:
        session = self._get_session()
        try:
            async with session.get(
                url,
                headers={
                    "User-Agent": "AstrBot-Pixiv-Lookup/1.0",
                    "Referer": "https://www.pixiv.net/",
                    "Accept": "image/*",
                },
                # 不跟随跳转，避免响应把下载引向未授权主机。
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise ImageDownloadError(f"图片服务器返回 HTTP {response.status}")
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
                if not content_type.casefold().startswith("image/"):
                    raise ImageDownloadError("图片服务器返回了非图片内容")
                if response.content_length and response.content_length > MAX_IMAGE_BYTES:
                    raise ImageTooLargeError("图片超过 50 MiB")

                chunks: list[bytes] = []
                size = 0
                async for chunk in response.content.iter_chunked(64 * 1024):
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        raise ImageTooLargeError("图片超过 50 MiB")
                    chunks.append(chunk)
                if not chunks:
                    raise ImageDownloadError("图片服务器返回了空图片")
                return DownloadedImage(
                    data=b"".join(chunks),
                    content_type=content_type,
                    quality=quality,
                    proxy_host=host,
                    source_url=url,
                )
        # Python 3.10 中 asyncio.TimeoutError 与内置 TimeoutError 尚不是同一类型，
        # 两者都捕获才能把不同 Python 版本的网络超时统一转换为插件错误。
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as exc:
            raise ImageDownloadError("图片下载网络请求失败") from exc

    async def fetch(self, page: ArtworkPage, preferred_quality: str) -> DownloadedImage:
        candidates = quality_candidates(page, preferred_quality)
        if not candidates:
            raise MetadataError("所选页面没有可用尺寸")

        failures: list[str] = []
        for quality, source_url in candidates:
            for host in self.hosts:
                try:
                    url = rewrite_image_url(source_url, host)
                    return await self._download(url, quality, host)
                except ImageDownloadError as exc:
                    failures.append(type(exc).__name__)
                    continue
        summary = ",".join(failures[-4:]) or "no_candidate"
        raise ImageDownloadError(f"没有可用的图片下载地址 ({summary})")

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
