"""通过 AstrBot 的 OneBot 11 适配器发送和撤回消息。"""

from __future__ import annotations

import base64
import time
from typing import Any
from uuid import uuid4

from astrbot.api import logger
from astrbot.api.message_components import Image, Node, Nodes, Plain

from .exceptions import BatchMessageSendError, MessageSendError, MetadataError
from .image_proxy import rewrite_image_url
from .models import ArtworkMessageItem, DownloadedImage

MAX_BATCH_MESSAGE_BYTES = 50 * 1024 * 1024


def _image_segment(
    image: DownloadedImage | str,
    *,
    inline: bool = False,
) -> dict[str, Any]:
    """发送图片字节或经过白名单校验的图片 URL。"""

    if isinstance(image, str):
        file = rewrite_image_url(image, "i.pixiv.re")
        return {"type": "image", "data": {"file": file}}

    file = ""
    if not inline and image.source_url:
        try:
            validated_url = rewrite_image_url(image.source_url, image.proxy_host)
        except MetadataError:
            pass
        else:
            if validated_url == image.source_url:
                file = validated_url

    if not file:
        encoded = base64.b64encode(image.data).decode("ascii")
        file = f"base64://{encoded}"
    return {"type": "image", "data": {"file": file}}


def random_forward_card(header: str, items: list[ArtworkMessageItem]) -> Nodes:
    """构造标题节点和单个作品节点，后者按顺序收纳所有图片及详情。"""

    content: list[Image | Plain] = []
    for item in items:
        content.extend(
            [
                Image.fromBytes(item.image.data),
                Plain(_join_detail(item.info_text, item.page_text)),
            ],
        )
    return Nodes(nodes=[
        Node(name="PixivBot", content=[Plain(header)]),
        Node(name="PixivBot", content=content),
    ])


def _text_segment(text: str) -> dict[str, Any]:
    return {"type": "text", "data": {"text": text}}


def _join_detail(info_text: str, page_text: str) -> str:
    return "\n".join(part for part in (info_text, page_text) if part)


def extract_message_id(response: object) -> str | None:
    """兼容不同 OneBot 实现的直接与 data 嵌套返回结构。"""

    if not isinstance(response, dict):
        return None
    value = response.get("message_id")
    if value is None and isinstance(response.get("data"), dict):
        value = response["data"].get("message_id")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def split_artwork_items(
    items: list[ArtworkMessageItem],
    max_bytes: int = MAX_BATCH_MESSAGE_BYTES,
) -> list[list[ArtworkMessageItem]]:
    """按原始图片体积拆分普通消息，限制单次传输大小。"""

    chunks: list[list[ArtworkMessageItem]] = []
    current: list[ArtworkMessageItem] = []
    current_size = 0
    for item in items:
        item_size = len(item.image.data) if isinstance(item.image, DownloadedImage) else 0
        if current and current_size + item_size > max_bytes:
            chunks.append(current)
            current = []
            current_size = 0
        current.append(item)
        current_size += item_size
    if current:
        chunks.append(current)
    return chunks


class OneBotMessageSender:
    """直接调用 OneBot 动作，以便取得后续撤回所需的 message_id。"""

    def __init__(self, nickname: str = "Pixiv 查询") -> None:
        self.nickname = nickname

    def _forward_node(self, self_id: str, content: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "type": "node",
            "data": {
                "user_id": self_id,
                "nickname": self.nickname,
                "content": content,
            },
        }

    @staticmethod
    def _routing(event: Any) -> tuple[bool, str, dict[str, object]]:
        platform_name = str(event.get_platform_name()).casefold()
        if platform_name != "aiocqhttp":
            raise MessageSendError("当前平台不是受支持的 aiocqhttp")
        group_id = str(event.get_group_id() or "").strip()
        target_id = group_id or str(event.get_sender_id() or "").strip()
        if not target_id.isdigit():
            raise MessageSendError("无法确定 QQ 发送目标")
        extra: dict[str, object] = {}
        self_id = str(event.get_self_id() or "").strip()
        if self_id:
            extra["self_id"] = self_id
        return bool(group_id), target_id, extra

    async def send_artwork(
        self,
        event: Any,
        info_text: str,
        page_text: str,
        image: DownloadedImage | str,
        *,
        as_forward: bool,
    ) -> str:
        bot = getattr(event, "bot", None)
        if bot is None or not hasattr(bot, "call_action"):
            raise MessageSendError("当前事件没有可用的 OneBot 客户端")
        is_group, target_id, routing = self._routing(event)
        try:
            if as_forward:
                self_id = str(event.get_self_id() or "0")
                content = [
                    _image_segment(image, inline=True),
                    _text_segment(_join_detail(info_text, page_text)),
                ]
                messages = [self._forward_node(self_id, content)]
                action = "send_group_forward_msg" if is_group else "send_private_forward_msg"
                target_key = "group_id" if is_group else "user_id"
                payload = {target_key: int(target_id), "messages": messages, **routing}
            else:
                action = "send_group_msg" if is_group else "send_private_msg"
                target_key = "group_id" if is_group else "user_id"
                payload = {
                    target_key: int(target_id),
                    "message": [
                        _image_segment(image),
                        _text_segment(_join_detail(info_text, page_text)),
                    ],
                    **routing,
                }
            response = await bot.call_action(action, **payload)
        except Exception as exc:
            raise MessageSendError("OneBot 发送图片失败") from exc

        message_id = extract_message_id(response)
        if message_id is None:
            raise MessageSendError("OneBot 未返回 message_id，无法保证撤回")
        return message_id

    async def send_artworks(
        self,
        event: Any,
        header_text: str,
        items: list[ArtworkMessageItem],
        *,
        as_forward: bool,
        pack_forward_images: bool = False,
    ) -> tuple[str, ...]:
        """发送一张转发卡片，或按体积拆分可以独立撤回的普通消息。"""

        if not items:
            return ()
        bot = getattr(event, "bot", None)
        try:
            if bot is None or not hasattr(bot, "call_action"):
                raise MessageSendError("当前事件没有可用的 OneBot 客户端")
            is_group, target_id, routing = self._routing(event)
        except MessageSendError as exc:
            raise BatchMessageSendError(
                "无法确定 OneBot 批量发送路由",
                image_count=len(items),
                diagnostics={"send_id": uuid4().hex[:12], "stage": "routing"},
            ) from exc
        # 合并转发一次提交一张卡片。
        chunks = [items] if as_forward else split_artwork_items(items, MAX_BATCH_MESSAGE_BYTES)
        message_ids: list[str] = []
        for chunk_index, chunk in enumerate(chunks, 1):
            chunk_header = header_text
            if len(chunks) > 1:
                chunk_header += f"\n发送批次：{chunk_index}/{len(chunks)}"
            started = time.monotonic()
            target_key = "group_id" if is_group else "user_id"
            action = "send_group" if is_group else "send_private"
            action += "_forward_msg" if as_forward else "_msg"
            diagnostics: dict[str, object] = {
                "send_id": uuid4().hex[:12],
                "stage": "build_payload",
                "sdk_class": type(bot).__name__,
                "target_type": "group" if is_group else "private",
                "target_suffix": f"***{target_id[-4:]}" if len(target_id) > 4 else "***",
                "batch": f"{chunk_index}/{len(chunks)}",
                "image_bytes": ",".join(
                    str(len(item.image.data)) if isinstance(item.image, DownloadedImage) else "url"
                    for item in chunk
                ),
            }
            try:
                if as_forward:
                    self_id = str(event.get_self_id() or "0")
                    if pack_forward_images:
                        artwork_content = []
                        for item in chunk:
                            artwork_content.extend([
                                _image_segment(item.image, inline=True),
                                _text_segment(_join_detail(item.info_text, item.page_text)),
                            ])
                        messages = [
                            self._forward_node(self_id, [_text_segment(chunk_header)]),
                            self._forward_node(self_id, artwork_content),
                        ]
                    else:
                        messages = []
                        for index, item in enumerate(chunk):
                            text = _join_detail(item.info_text, item.page_text)
                            if index == 0 and chunk_header:
                                text = chunk_header + "\n" + text
                            messages.append(self._forward_node(self_id, [
                                _image_segment(item.image, inline=True), _text_segment(text),
                            ]))
                    payload = {target_key: int(target_id), "messages": messages, **routing}
                    segments = [segment for node in messages for segment in node["data"]["content"]]
                    diagnostics["node_count"] = len(messages)
                    diagnostics["node_fields"] = ",".join(messages[0]["data"])
                else:
                    message = [_text_segment(chunk_header)]
                    for item in chunk:
                        message.extend(
                            [
                                _image_segment(item.image),
                                _text_segment(
                                    "\n\n" + _join_detail(item.info_text, item.page_text),
                                ),
                            ],
                        )
                    payload = {target_key: int(target_id), "message": message, **routing}
                    segments = message
                    diagnostics["node_count"] = 0

                files = [
                    segment["data"]["file"] for segment in segments if segment["type"] == "image"
                ]
                inline_images = [file for file in files if file.startswith("base64://")]
                diagnostics.update(
                    base64_images=len(inline_images),
                    url_images=len(files) - len(inline_images),
                    base64_bytes=sum(len(file) - len("base64://") for file in inline_images),
                    prepare_ms=int((time.monotonic() - started) * 1000),
                )
                request_summary = " ".join(
                    f"{key}={value}" for key, value in diagnostics.items() if key != "stage"
                )
                logger.info(
                    f"[PixivLookup] 调用 OneBot 发送批量图片 stage=call_action "
                    f"action={action} image_count={len(chunk)} {request_summary}"
                )
                diagnostics["stage"] = "call_action"
                started = time.monotonic()
                response = await bot.call_action(action, **payload)
            except Exception as exc:
                raise BatchMessageSendError(
                    "OneBot 批量发送图片失败",
                    tuple(message_ids),
                    action=action,
                    image_count=len(chunk),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    diagnostics=diagnostics,
                ) from exc

            duration_ms = int((time.monotonic() - started) * 1000)
            message_id = extract_message_id(response)
            if message_id is None:
                diagnostics.update(stage="response", response_type=type(response).__name__)
                if isinstance(response, dict):
                    status = response.get("status")
                    retcode = response.get("retcode")
                    if status in ("ok", "failed", "async"):
                        diagnostics["status"] = status
                    if type(retcode) is int:
                        diagnostics["retcode"] = retcode
                raise BatchMessageSendError(
                    "OneBot 未返回 message_id，无法保证撤回",
                    tuple(message_ids),
                    action=action,
                    image_count=len(chunk),
                    duration_ms=duration_ms,
                    diagnostics=diagnostics,
                )
            message_ids.append(message_id)
            logger.info(
                f"[PixivLookup] OneBot 已返回消息 ID stage=confirmed "
                f"send_id={diagnostics['send_id']} action={action} duration_ms={duration_ms}"
            )
        return tuple(message_ids)

    async def recall(self, bot: Any, message_id: str, self_id: str = "") -> None:
        kwargs: dict[str, object] = {
            "message_id": int(message_id) if message_id.isdigit() else message_id,
        }
        if self_id:
            kwargs["self_id"] = self_id
        try:
            await bot.call_action("delete_msg", **kwargs)
        except Exception as exc:
            raise MessageSendError("OneBot 撤回消息失败") from exc
