from __future__ import annotations

import base64

import pytest
from astrbot_plugin_pixiv_lookup_claydeck.exceptions import (
    BatchMessageSendError,
    MessageSendError,
)
from astrbot_plugin_pixiv_lookup_claydeck.messaging import (
    OneBotMessageSender,
    extract_message_id,
    split_artwork_items,
)
from astrbot_plugin_pixiv_lookup_claydeck.models import ArtworkMessageItem, DownloadedImage


class FakeBot:
    def __init__(self, response=None, error: Exception | None = None):
        self.response = {"message_id": 987} if response is None else response
        self.error = error
        self.calls = []

    async def call_action(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if self.error:
            raise self.error
        return self.response


class FakeEvent:
    def __init__(self, *, group_id="10001", sender_id="20002", platform="aiocqhttp"):
        self.bot = FakeBot()
        self.group_id = group_id
        self.sender_id = sender_id
        self.platform = platform

    def get_platform_name(self):
        return self.platform

    def get_group_id(self):
        return self.group_id

    def get_sender_id(self):
        return self.sender_id

    def get_self_id(self):
        return "30003"


def image() -> DownloadedImage:
    return DownloadedImage(
        b"image-bytes",
        "image/jpeg",
        "large",
        "i.pixiv.re",
        "https://i.pixiv.re/image.jpg",
    )


def batch_item(data=b"image-bytes", label="作品") -> ArtworkMessageItem:
    image_value = DownloadedImage(
        data,
        "image/jpeg",
        "large",
        "i.pixiv.re",
        "https://i.pixiv.re/image.jpg",
    )
    return ArtworkMessageItem(label, "第 1/1 幅", image_value)


@pytest.mark.parametrize(
    ("response", "expected"),
    [({"message_id": 1}, "1"), ({"data": {"message_id": "2"}}, "2"), ({}, None)],
)
def test_extract_message_id(response, expected):
    assert extract_message_id(response) == expected


@pytest.mark.anyio
async def test_group_forward_payload_and_message_id():
    event = FakeEvent()
    sender = OneBotMessageSender()
    message_id = await sender.send_artwork(event, "信息", "第 1/2 幅", image(), as_forward=True)

    assert message_id == "987"
    action, payload = event.bot.calls[0]
    assert action == "send_group_forward_msg"
    assert payload["group_id"] == 10001
    assert payload["self_id"] == "30003"
    assert len(payload["messages"]) == 1
    node = payload["messages"][0]
    assert node["type"] == "node"
    assert node["data"]["nickname"] == "Pixiv 查询"
    assert node["data"]["user_id"] == "30003"
    image_file = node["data"]["content"][0]["data"]["file"]
    assert node["data"]["content"][1]["data"]["text"] == "信息\n第 1/2 幅"
    assert image_file == "base64://" + base64.b64encode(image().data).decode("ascii")


@pytest.mark.anyio
async def test_private_normal_payload():
    event = FakeEvent(group_id="")
    sender = OneBotMessageSender()
    await sender.send_artwork(event, "信息", "第 1/1 幅", image(), as_forward=False)

    action, payload = event.bot.calls[0]
    assert action == "send_private_msg"
    assert payload["user_id"] == 20002
    assert payload["message"][0]["type"] == "image"
    assert payload["message"][1]["data"]["text"] == "信息\n第 1/1 幅"


@pytest.mark.anyio
async def test_group_normal_payload():
    event = FakeEvent()
    await OneBotMessageSender().send_artwork(
        event,
        "信息",
        "第 1/1 幅",
        image(),
        as_forward=False,
    )
    action, payload = event.bot.calls[0]
    assert action == "send_group_msg"
    assert payload["group_id"] == 10001


@pytest.mark.anyio
async def test_private_forward_uses_onebot_private_action():
    event = FakeEvent(group_id="")
    await OneBotMessageSender().send_artwork(
        event,
        "信息",
        "第 1/1 幅",
        image(),
        as_forward=True,
    )
    assert event.bot.calls[0][0] == "send_private_forward_msg"


@pytest.mark.anyio
async def test_send_rejects_wrong_platform_and_missing_message_id():
    with pytest.raises(MessageSendError):
        await OneBotMessageSender().send_artwork(
            FakeEvent(platform="webchat"),
            "信息",
            "页码",
            image(),
            as_forward=False,
        )

    event = FakeEvent()
    event.bot.response = {"status": "ok", "data": {}}
    with pytest.raises(MessageSendError, match="message_id"):
        await OneBotMessageSender().send_artwork(
            event,
            "信息",
            "页码",
            image(),
            as_forward=False,
        )


@pytest.mark.anyio
async def test_send_and_recall_wrap_onebot_failures():
    event = FakeEvent()
    event.bot.error = RuntimeError("transport down")
    with pytest.raises(MessageSendError):
        await OneBotMessageSender().send_artwork(
            event,
            "信息",
            "页码",
            image(),
            as_forward=False,
        )
    with pytest.raises(MessageSendError):
        await OneBotMessageSender().recall(event.bot, "987", "30003")


@pytest.mark.anyio
async def test_recall_uses_delete_msg_and_numeric_id():
    bot = FakeBot()
    await OneBotMessageSender().recall(bot, "987", "30003")
    assert bot.calls == [("delete_msg", {"message_id": 987, "self_id": "30003"})]


def test_batch_items_are_split_by_raw_image_size():
    chunks = split_artwork_items(
        [batch_item(b"12"), batch_item(b"34"), batch_item(b"5")],
        max_bytes=3,
    )
    assert [len(chunk) for chunk in chunks] == [1, 2]


@pytest.mark.anyio
@pytest.mark.parametrize("group_id", ["10001", ""])
async def test_batch_forward_and_normal_payloads(group_id):
    sender = OneBotMessageSender()
    event = FakeEvent(group_id=group_id)
    ids = await sender.send_artworks(
        event,
        "画师信息",
        [batch_item(b"image-one", "作品一"), batch_item(b"image-two", "作品二")],
        as_forward=True,
    )
    assert ids == ("987",)
    assert len(event.bot.calls) == 1
    action, payload = event.bot.calls[0]
    if group_id:
        assert action == "send_group_forward_msg"
        assert payload["group_id"] == 10001
    else:
        assert action == "send_private_forward_msg"
        assert payload["user_id"] == 20002
    nodes = payload["messages"]
    assert len(nodes) == 2
    assert all(node["type"] == "node" for node in nodes)
    assert all(node["data"]["nickname"] == "Pixiv 查询" for node in nodes)
    assert all(node["data"]["user_id"] == "30003" for node in nodes)
    for node, expected in zip(nodes, (b"image-one", b"image-two"), strict=True):
        content = node["data"]["content"]
        assert content[0]["type"] == "image"
        assert content[1]["type"] == "text"
        file = content[0]["data"]["file"]
        assert file.startswith("base64://")
        assert base64.b64decode(file.removeprefix("base64://")) == expected
    first_text = nodes[0]["data"]["content"][1]["data"]["text"]
    second_text = nodes[1]["data"]["content"][1]["data"]["text"]
    assert first_text.startswith("画师信息\n")
    assert "作品一" in first_text
    assert "作品二" in second_text

    private_event = FakeEvent(group_id="")
    await sender.send_artworks(
        private_event,
        "画师信息",
        [batch_item()],
        as_forward=False,
    )
    action, payload = private_event.bot.calls[0]
    assert action == "send_private_msg"
    assert payload["message"][0]["data"]["text"] == "画师信息"
    assert payload["message"][1]["type"] == "image"
    assert payload["message"][2]["type"] == "text"


@pytest.mark.anyio
async def test_batch_forward_records_action_and_does_not_retry_timeout():
    class TimeoutBot:
        def __init__(self):
            self.calls = []

        async def call_action(self, action, **kwargs):
            self.calls.append((action, kwargs))
            raise RuntimeError("send timed out")

    event = FakeEvent()
    event.bot = TimeoutBot()
    with pytest.raises(BatchMessageSendError) as error:
        await OneBotMessageSender().send_artworks(
            event,
            "画师信息",
            [batch_item(label="作品一"), batch_item(label="作品二")],
            as_forward=True,
        )

    assert len(event.bot.calls) == 1
    assert error.value.action == "send_group_forward_msg"
    assert error.value.image_count == 2
    assert error.value.duration_ms >= 0
    assert error.value.message_ids == ()
    assert error.value.diagnostics["stage"] == "call_action"


@pytest.mark.anyio
async def test_batch_failure_diagnostics_distinguish_build_and_missing_message_id(monkeypatch):
    sender = OneBotMessageSender()
    event = FakeEvent()
    event.bot.response = {"status": "ok", "retcode": 0, "data": {}}
    items = [batch_item()]
    with pytest.raises(BatchMessageSendError) as missing_id:
        await sender.send_artworks(event, "信息", items, as_forward=True)
    assert missing_id.value.diagnostics["stage"] == "response"
    assert missing_id.value.diagnostics["status"] == "ok"
    assert missing_id.value.diagnostics["retcode"] == 0

    def invalid_node(*_args):
        raise ValueError("invalid node")

    monkeypatch.setattr(sender, "_forward_node", invalid_node)
    with pytest.raises(BatchMessageSendError) as build_failure:
        await sender.send_artworks(event, "信息", items, as_forward=True)
    assert build_failure.value.diagnostics["stage"] == "build_payload"
    assert isinstance(build_failure.value.__cause__, ValueError)
    assert len(event.bot.calls) == 1


@pytest.mark.anyio
async def test_batch_normal_rejects_untrusted_image_url():
    from dataclasses import replace

    item = batch_item(label="作品")
    unsafe_image = replace(item.image, source_url="https://example.com/image.jpg")
    event = FakeEvent()
    await OneBotMessageSender().send_artworks(
        event,
        "画师信息",
        [replace(item, image=unsafe_image)],
        as_forward=False,
    )

    image_file = event.bot.calls[0][1]["message"][1]["data"]["file"]
    assert image_file.startswith("base64://")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("as_forward", "pack_forward_images"), [(False, False), (True, False), (True, True)]
)
async def test_batch_sends_original_link_as_text_and_preserves_normal_image(
    as_forward, pack_forward_images,
):
    event = FakeEvent()
    link_text = "图片地址：https://i.pixiv.re/img-original/2_p0.jpg"
    assert await OneBotMessageSender().send_artworks(
        event,
        "混合作品",
        [batch_item(), ArtworkMessageItem(link_text, "", None)],
        as_forward=as_forward,
        pack_forward_images=pack_forward_images,
    ) == ("987",)

    (action, payload), = event.bot.calls
    if as_forward:
        assert action == "send_group_forward_msg"
        segments = [segment for node in payload["messages"] for segment in node["data"]["content"]]
    else:
        assert action == "send_group_msg"
        segments = payload["message"]
    images = [segment for segment in segments if segment["type"] == "image"]
    assert len(images) == 1
    assert link_text in segments[-1]["data"]["text"]
    assert segments[-1]["type"] == "text"


@pytest.mark.anyio
async def test_batch_partial_failure_preserves_previous_message_ids(monkeypatch):
    class SequenceBot:
        def __init__(self):
            self.calls = []
            self.responses = [{"message_id": 1}, RuntimeError("transport down")]

        async def call_action(self, action, **kwargs):
            self.calls.append((action, kwargs))
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr("astrbot_plugin_pixiv_lookup_claydeck.messaging.MAX_BATCH_MESSAGE_BYTES", 3)
    event = FakeEvent()
    event.bot = SequenceBot()
    with pytest.raises(BatchMessageSendError) as error:
        await OneBotMessageSender().send_artworks(
            event,
            "画师信息",
            [batch_item(b"12"), batch_item(b"34")],
            as_forward=False,
        )
    assert error.value.message_ids == ("1",)
    assert len(event.bot.calls) == 2
