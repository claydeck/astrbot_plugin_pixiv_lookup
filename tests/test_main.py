from __future__ import annotations

import json
import random
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from astrbot_plugin_pixiv_lookup_claydeck.exceptions import (
    BatchMessageSendError,
    ImageDownloadError,
    ProviderError,
)
from astrbot_plugin_pixiv_lookup_claydeck.main import (
    DEFAULT_ARTIST_COMMAND,
    DEFAULT_COMMAND,
    PLUGIN_VERSION,
    TEMP_ARTIST_COMMAND,
    TEMP_ARTWORK_COMMAND,
    TEMP_RANDOM_COMMAND,
    TEMP_TAG_COMMAND,
    PixivLookupPlugin,
    _safe_send_error_text,
    _send_error_details,
    normalize_command_name,
    parse_artist_command_args,
    parse_command_args,
)
from astrbot_plugin_pixiv_lookup_claydeck.models import (
    ArtistArtworkEntry,
    ArtistProfile,
    ArtistWorks,
    Artwork,
    ArtworkPage,
    DownloadedImage,
    Rating,
)
from astrbot_plugin_pixiv_lookup_claydeck.tag_search import TagSearchEntry, TagSearchPage


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("123", (123, 1)), ("123 2", (123, 2)), ("  123   3 ", (123, 3))],
)
def test_parse_command_args(raw, expected):
    assert parse_command_args(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "-1", "0", "1 0", "1 two", "1 2 3"])
def test_parse_command_args_rejects_invalid_input(raw):
    with pytest.raises(ValueError):
        parse_command_args(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("42", (42, 1, "latest")),
        ("42 5", (42, 5, "latest")),
        ("42 5 1", (42, 5, "latest")),
        ("42 5 0", (42, 5, "pick")),
        ("42 latest", (42, 1, "latest")),
        ("42 latest 5", (42, 5, "latest")),
        ("42 pick 5", (42, 5, "pick")),
        ("42 13 0", (42, 13, "pick")),
        ("42 pick 13", (42, 13, "pick")),
    ],
)
def test_parse_artist_command_args_supports_numeric_and_keyword_modes(raw, expected):
    query = parse_artist_command_args(raw)
    assert (query.artist_id, query.number, query.mode) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "abc", "0", "42 0", "42 11", "42 2 2", "42 pick", "42 x 2", "42 1 0 extra"],
)
def test_parse_artist_command_args_rejects_invalid_input(raw):
    with pytest.raises(ValueError):
        parse_artist_command_args(raw)


def test_artist_latest_limit_is_configurable_but_never_exceeds_twenty():
    query = parse_artist_command_args("42 latest 13", latest_limit=20)
    assert (query.number, query.mode) == (13, "latest")

    with pytest.raises(ValueError, match="1-20"):
        parse_artist_command_args("42 21 1", latest_limit=99)


def test_normalize_command_accepts_optional_slash_and_rejects_spaces():
    assert normalize_command_name("pi") == "pi"
    assert normalize_command_name("/pixiv") == "pixiv"
    with pytest.raises(ValueError):
        normalize_command_name("pixiv search")


def test_config_schema_has_required_defaults_and_ranges():
    schema_path = Path(__file__).resolve().parents[1] / "_conf_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert list(schema) == [
        "global_settings",
        "pixiv_connection",
        "random_query",
        "artwork_query",
        "artist_query",
        "tag_query",
        "session_policies",
    ]
    global_items = schema["global_settings"]["items"]
    connection_items = schema["pixiv_connection"]["items"]
    random_items = schema["random_query"]["items"]
    artwork_items = schema["artwork_query"]["items"]
    artist_items = schema["artist_query"]["items"]
    tag_items = schema["tag_query"]["items"]
    assert all(
        group["type"] == "object"
        for name, group in schema.items()
        if name != "session_policies"
    )
    assert schema["session_policies"]["type"] == "template_list"
    assert list(global_items) == [
        "r18_enabled",
        "r18g_enabled",
        "r18_recall_seconds",
        "image_size",
        "sensitive_thumbnail_proxy_enabled",
        "send_as_forward",
        "image_proxy_enabled",
        "primary_image_proxy",
        "request_timeout",
        "log_retention_days",
        "recall_enabled",
        "global_safety_terms",
        "keyword_match_mode",
    ]
    assert list(random_items) == ["random_command_name", "random_max_results"]
    assert random_items["random_command_name"]["default"] == "p"
    assert random_items["random_max_results"]["default"] == 10
    assert random_items["random_max_results"]["slider"] == {"min": 1, "max": 10, "step": 1}
    assert list(artist_items) == ["artist_command_name", "artist_max_results"]
    assert list(tag_items) == [
        "tag_command_name",
        "tag_search_target",
        "tag_allow_ai",
        "tag_sort",
        "tag_popular_fallback_enabled",
        "tag_popular_bookmark_threshold",
        "tag_translate_enabled",
    ]
    assert connection_items["pixiv_refresh_token"]["default"] == ""
    assert artwork_items["command_name"]["default"] == "pi"
    assert artist_items["artist_command_name"]["default"] == "pa"
    assert tag_items["tag_command_name"]["default"] == "pt"
    assert tag_items["tag_search_target"]["default"] == "partial_match_for_tags"
    assert tag_items["tag_allow_ai"]["default"] is False
    assert tag_items["tag_sort"]["default"] == "date_desc"
    assert tag_items["tag_popular_fallback_enabled"]["default"] is True
    assert tag_items["tag_popular_bookmark_threshold"]["default"] == 500
    assert tag_items["tag_translate_enabled"]["default"] is True
    assert artist_items["artist_max_results"]["default"] == 10
    assert artist_items["artist_max_results"]["slider"] == {
        "min": 1,
        "max": 20,
        "step": 1,
    }
    assert global_items["r18_enabled"]["default"] is False
    assert global_items["r18g_enabled"]["default"] is False
    assert global_items["r18_recall_seconds"]["default"] == 120
    assert global_items["r18_recall_seconds"]["slider"] == {
        "min": 5,
        "max": 120,
        "step": 5,
    }
    assert global_items["image_size"]["options"] == [
        "original",
        "large",
        "medium",
        "square_medium",
    ]
    assert global_items["image_proxy_enabled"]["type"] == "bool"
    assert global_items["image_proxy_enabled"]["default"] is True
    assert global_items["sensitive_thumbnail_proxy_enabled"]["default"] is False
    assert global_items["primary_image_proxy"]["options"] == [
        "i.pixiv.re",
        "i.pixiv.nl",
    ]


def test_grouped_config_is_read_and_legacy_flat_config_is_migrated():
    grouped = PixivLookupPlugin(
        object(),
        {
            "global_settings": {
                "r18_enabled": True,
                "image_size": "medium",
                "image_proxy_enabled": False,
            },
            "artist_query": {"artist_command_name": "artist", "artist_max_results": 17},
            "tag_query": {"tag_sort": "date_asc"},
        },
    )
    assert grouped._cfg_bool("r18_enabled", False) is True
    assert grouped._cfg_str("image_size") == "medium"
    assert grouped._cfg_bool("image_proxy_enabled", True) is False
    assert grouped._configured_command("artist_command_name", "pa") == "artist"
    assert grouped._cfg_int("artist_max_results", 10, 1, 20) == 17
    assert grouped._cfg_str("tag_sort") == "date_asc"

    class SavingConfig(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.save_calls = 0

        def save_config(self):
            self.save_calls += 1

    legacy = SavingConfig(
        {
            "r18_enabled": True,
            "artist_command_name": "artist",
            "tag_sort": "date_asc",
        },
    )
    migrated = PixivLookupPlugin(object(), legacy)

    assert legacy.save_calls == 1
    assert "r18_enabled" not in legacy
    assert legacy["global_settings"]["r18_enabled"] is True
    assert legacy["artist_query"]["artist_command_name"] == "artist"
    assert legacy["tag_query"]["tag_sort"] == "date_asc"
    assert migrated._cfg_bool("r18_enabled", False) is True
    assert migrated._cfg_bool("image_proxy_enabled", True) is True


def test_version_metadata_and_readme_notice_are_synchronized():
    root = Path(__file__).resolve().parents[1]
    metadata = (root / "metadata.yaml").read_text(encoding="utf-8")
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    package_version = PLUGIN_VERSION.removeprefix("v")
    assert f"version: {PLUGIN_VERSION}" in metadata.splitlines()
    assert f'version = "{package_version}"' in project.splitlines()
    release_heading = f"## {PLUGIN_VERSION} 更新内容（"
    assert any(line.startswith(release_heading) for line in readme.splitlines())
    assert "Pixiv 查询" in metadata
    assert "/pa" in readme
    assert "/pt" in readme


class FakeLog:
    def __init__(self):
        self.events = []

    def info(self, event, **fields):
        self.events.append(("info", event, fields))

    def warning(self, event, **fields):
        self.events.append(("warning", event, fields))


def install_command_module(monkeypatch, rename):
    module = types.ModuleType("astrbot.core.star.command_management")
    module.rename_command = rename
    monkeypatch.setitem(sys.modules, "astrbot.core.star.command_management", module)


@pytest.mark.anyio
async def test_command_name_is_synchronized(monkeypatch):
    calls = []

    async def rename(handler, command, aliases):
        calls.append((handler, command, aliases))

    install_command_module(monkeypatch, rename)
    plugin = PixivLookupPlugin(
        object(),
        {
            "random_query": {"random_command_name": "/random"},
            "command_name": "/pixiv",
            "tag_command_name": "/tags",
        },
    )
    plugin.file_logs = FakeLog()
    await plugin._configure_commands()
    assert [call[1] for call in calls] == [
        TEMP_RANDOM_COMMAND,
        TEMP_ARTWORK_COMMAND,
        TEMP_ARTIST_COMMAND,
        TEMP_TAG_COMMAND,
        "random",
        "pixiv",
        "pa",
        "tags",
    ]
    assert plugin._active_commands["random"] == "random"
    assert len(plugin._command_records) == 4


@pytest.mark.anyio
async def test_command_conflict_falls_back_to_pi(monkeypatch):
    calls = []

    async def rename(handler, command, aliases):
        calls.append(command)
        if command == "occupied":
            raise ValueError("conflict")

    install_command_module(monkeypatch, rename)
    plugin = PixivLookupPlugin(object(), {"command_name": "occupied"})
    plugin.file_logs = FakeLog()
    await plugin._configure_commands()
    assert calls == [
        TEMP_RANDOM_COMMAND,
        TEMP_ARTWORK_COMMAND,
        TEMP_ARTIST_COMMAND,
        TEMP_TAG_COMMAND,
        "p",
        "occupied",
        "pi",
        "pa",
        "pt",
    ]
    assert len(plugin._command_records) == 4


@pytest.mark.anyio
async def test_two_configured_commands_cannot_have_the_same_name(monkeypatch):
    calls = []

    async def rename(handler, command, aliases):
        calls.append(command)

    install_command_module(monkeypatch, rename)
    plugin = PixivLookupPlugin(
        object(),
        {"random_query": {"random_command_name": "/same"}, "command_name": "same"},
    )
    plugin.file_logs = FakeLog()
    await plugin._configure_commands()
    assert calls == [
        TEMP_RANDOM_COMMAND,
        TEMP_ARTWORK_COMMAND,
        TEMP_ARTIST_COMMAND,
        TEMP_TAG_COMMAND,
        "p",
        DEFAULT_COMMAND,
        DEFAULT_ARTIST_COMMAND,
        "pt",
    ]
    assert any(event[1] == "command_group_conflict" for event in plugin.file_logs.events)


@pytest.mark.anyio
async def test_phelp_is_reserved_from_query_command_renaming(monkeypatch):
    calls = []

    async def rename(handler, command, aliases):
        calls.append(command)

    install_command_module(monkeypatch, rename)
    plugin = PixivLookupPlugin(object(), {"random_query": {"random_command_name": "phelp"}})
    plugin.file_logs = FakeLog()

    await plugin._configure_commands()

    assert calls == [
        TEMP_RANDOM_COMMAND,
        TEMP_ARTWORK_COMMAND,
        TEMP_ARTIST_COMMAND,
        TEMP_TAG_COMMAND,
        "p",
        "pi",
        "pa",
        "pt",
    ]
    assert plugin._active_commands["random"] == "p"
    assert any(
        event[1] == "command_reserved_conflict"
        for event in plugin.file_logs.events
    )


def test_send_error_details_keep_onebot_reason_and_redact_sensitive_values():
    class ActionFailed(Exception):
        result = {
            "retcode": 1200,
            "status": "failed",
            "message": "send failed: token=secret-value",
            "wording": "image rejected at C:\\private\\image.jpg https://example.test/a?key=secret",
            "private_payload": "must not be logged",
        }

    details = _send_error_details(ActionFailed())

    assert details == {
        "retcode": 1200,
        "status": "failed",
        "message": "send failed: token=[redacted]",
        "wording": "image rejected at [path] [url]",
    }
    assert "private_payload" not in str(details)


def test_send_error_details_use_sanitized_exception_when_no_onebot_result():
    error = RuntimeError("failed C:\\private\\file.png with Bearer abc123")

    assert _send_error_details(error) == {
        "retcode": None,
        "status": None,
        "message": "failed [path] with Bearer [redacted]",
        "wording": "",
    }
    assert _safe_send_error_text("x" * 3000) == "x" * 512
    assert _safe_send_error_text("error file=base64://cHJpdmF0ZQ==") == "error file=[image]"
    assert _safe_send_error_text("error at /app/data/image.jpg") == "error at [path]"
    assert _safe_send_error_text("QQ account 123456789") == "QQ account [id]"


def test_batch_send_failure_logs_onebot_diagnostics_to_console_and_file(monkeypatch):
    import astrbot_plugin_pixiv_lookup_claydeck.main as main_module

    console = []
    monkeypatch.setattr(main_module.logger, "warning", console.append)
    file_logs = FakeLog()
    plugin = PixivLookupPlugin(object(), {})
    plugin.file_logs = file_logs

    class ActionFailed(Exception):
        result = {"retcode": 1200, "status": "failed", "wording": "图片格式不支持"}

    error = BatchMessageSendError(
        "OneBot 批量发送图片失败",
        action="send_group_forward_msg",
        image_count=2,
        duration_ms=15123,
    )
    error.__cause__ = ActionFailed()
    plugin._log_batch_send_failure("random", "safe", error)

    assert len(console) == 1
    assert 'retcode=1200' in console[0]
    assert 'wording="图片格式不支持"' in console[0]
    assert "failure_kind=adapter_rejected" in console[0]
    assert "delivery_state=unknown" in console[0]
    assert "action=send_group_forward_msg image_count=2 duration_ms=15123" in console[0]
    event = next(item for item in file_logs.events if item[1] == "batch_message_send_failed")
    assert event[2]["retcode"] == 1200
    assert event[2]["wording"] == "图片格式不支持"
    assert event[2]["failure_kind"] == "adapter_rejected"
    assert event[2]["delivery_state"] == "unknown"
    assert event[2]["action"] == "send_group_forward_msg"
    assert event[2]["image_count"] == 2


@pytest.mark.parametrize("wording", [
    "send reply 398 timed out after [id] ms",
    "OIDB error -1 on 0x11c4_100: OidbSvcTrpcTcp.0x11c4_100 got no reply from QQ within 15 s",
])
def test_send_timeout_is_classified_and_user_message_warns_about_unknown_delivery(wording):
    from astrbot_plugin_pixiv_lookup_claydeck.main import _send_failure_kind

    class ActionFailed(Exception):
        result = {
            "retcode": 100,
            "status": "failed",
            "wording": wording,
        }

    error = ActionFailed()
    assert _send_failure_kind(error) == "timeout"
    assert PixivLookupPlugin._batch_send_failure_text(
        "全年龄随机作品", (), sensitive=False, error=error
    ) == (
        "全年龄随机作品发送超时，送达状态未知：请先检查会话，确认没有收到后再重试"
    )


def make_artwork(rating=Rating.SAFE):
    return Artwork(
        illust_id=123,
        title="作品",
        author_name="作者",
        author_id=1,
        author_account="author",
        create_date="",
        artwork_type="illust",
        caption="",
        tags=(),
        rating=rating,
        width=100,
        height=100,
        pages=(
            ArtworkPage(1, {"large": "https://i.pximg.net/1.jpg"}),
            ArtworkPage(2, {"large": "https://i.pximg.net/2.jpg"}),
        ),
    )


def make_artist_works(*artworks, exhausted=True):
    return ArtistWorks(
        profile=ArtistProfile(42, "画师", "artist", len(artworks)),
        entries=tuple(
            ArtistArtworkEntry(index, artwork.illust_id, artwork)
            for index, artwork in enumerate(artworks, 1)
        ),
        exhausted=exhausted,
    )


class FakeProvider:
    def __init__(self, artwork, artist_works=None, tag_page=None):
        self.artwork = artwork
        self.artist_works = artist_works
        self.tag_page = tag_page
        self.closed = False
        self.artist_calls = []
        self.tag_calls = []

    async def get_artwork(self, illust_id):
        return self.artwork

    async def get_artist_artworks(self, artist_id, limit, start_position=1):
        self.artist_calls.append((artist_id, limit, start_position))
        if self.artist_works is None:
            return None
        entries = tuple(
            entry
            for entry in self.artist_works.entries
            if entry.position >= start_position
        )[:limit]
        return replace(self.artist_works, entries=entries)

    async def search_tag_page(self, word, **kwargs):
        self.tag_calls.append((word, kwargs))
        return self.tag_page

    async def close(self):
        self.closed = True


class FakeProxy:
    def __init__(self):
        self.closed = False
        self.calls = []

    async def fetch(self, page, quality):
        self.calls.append((page.index, quality))
        return DownloadedImage(b"image", "image/jpeg", quality, "i.pixiv.re")

    async def close(self):
        self.closed = True


class FakeSender:
    def __init__(self):
        self.calls = []
        self.batch_calls = []

    async def send_artwork(self, event, info, page, image, *, as_forward):
        self.calls.append((page, as_forward))
        return "88"

    async def send_artworks(self, event, header, items, *, as_forward, pack_forward_images=False):
        self.batch_calls.append((header, items, as_forward))
        return (str(90 + len(self.batch_calls)),)

    async def recall(self, bot, message_id, self_id=""):
        self.calls.append(("recall", message_id, self_id))


class FakeRecall:
    def __init__(self):
        self.calls = []

    def schedule(self, *args):
        self.calls.append(args)

    async def shutdown(self):
        self.calls.append(("shutdown",))


class FakeEvent:
    bot = object()

    def __init__(self, umo="onebot:GroupMessage:default"):
        self.stopped = False
        self.unified_msg_origin = umo

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text):
        return text

    def get_self_id(self):
        return "42"


class RecordingOneBotEvent(FakeEvent):
    def __init__(self, umo="onebot:GroupMessage:default"):
        super().__init__(umo)
        self.bot = self
        self.calls = []

    def get_platform_name(self):
        return "aiocqhttp"

    def get_group_id(self):
        return "10001"

    async def call_action(self, action, **payload):
        self.calls.append((action, payload))
        return {"message_id": 88}


def sensitive_link_artwork(rating=Rating.R18):
    return replace(
        make_artwork(rating),
        pages=(ArtworkPage(1, {
            "original": "https://i.pximg.net/img-original/1_p0.jpg",
            "large": "https://i.pximg.net/img-master/1_p0_master1200.jpg",
            "square_medium": "https://i.pximg.net/c/360x360/1_p0_square1200.jpg",
        }),),
    )


@pytest.mark.anyio
@pytest.mark.parametrize(("rating", "as_forward"), [(Rating.R18, True), (Rating.R18G, False)])
async def test_pi_only_sends_text_for_sensitive_link_mode(rating, as_forward):
    event = RecordingOneBotEvent("onebot:GroupMessage:10001")
    plugin = PixivLookupPlugin(object(), {
        "sensitive_thumbnail_proxy_enabled": True,
        "send_as_forward": as_forward,
        "session_policies": [{
            "sessions": [event.unified_msg_origin],
            "r18_enabled": rating is Rating.R18,
            "r18g_enabled": rating is Rating.R18G,
        }],
    })
    plugin.provider = FakeProvider(sensitive_link_artwork(rating))
    plugin.image_proxy = FakeProxy()
    plugin.recall_manager = FakeRecall()

    assert [result async for result in plugin.pixiv_lookup(event, "123")] == []
    assert plugin.image_proxy.calls == []
    (action, payload), = event.calls
    if as_forward:
        assert action == "send_group_forward_msg"
        segments = payload["messages"][0]["data"]["content"]
    else:
        assert action == "send_group_msg"
        segments = payload["message"]
    assert [segment["type"] for segment in segments] == ["text"]
    text = segments[0]["data"]["text"]
    assert "作品 ID：123" in text
    assert text.splitlines()[-2:] == [
        "缩略图地址：https://i.pixiv.re/c/360x360/1_p0_square1200.jpg",
        "原图地址：https://i.pixiv.re/img-original/1_p0.jpg",
    ]
    assert "master1200" not in text


@pytest.mark.anyio
@pytest.mark.parametrize(("url_key", "label"), [("original", "原图"), ("square_medium", "缩略图")])
@pytest.mark.parametrize("invalid_url", [None, "https://example.com/1.jpg", "https://i.pximg.net/"])
async def test_pi_rejects_invalid_image_link_without_download_or_send(url_key, label, invalid_url):
    event = RecordingOneBotEvent()
    plugin = PixivLookupPlugin(object(), {
        "sensitive_thumbnail_proxy_enabled": True,
        "r18_enabled": True,
    })
    artwork = sensitive_link_artwork()
    urls = dict(artwork.pages[0].urls)
    if invalid_url is None:
        del urls[url_key]
    else:
        urls[url_key] = invalid_url
    plugin.provider = FakeProvider(replace(artwork, pages=(ArtworkPage(1, urls),)))
    plugin.image_proxy = FakeProxy()

    results = [result async for result in plugin.pixiv_lookup(event, "123")]

    assert results == [f"敏感作品{label}反代地址缺失或无效，已停止发送。"]
    assert plugin.image_proxy.calls == []
    assert event.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("query", ["2", "白丝 2"])
async def test_p_sends_mixed_link_and_image_in_one_recalled_card(monkeypatch, query):
    monkeypatch.setattr(random, "shuffle", lambda _: None)
    safe = replace(sensitive_link_artwork(Rating.SAFE), illust_id=301)
    sensitive = replace(sensitive_link_artwork(), illust_id=302)
    page = TagSearchPage(
        (TagSearchEntry(1, 301, safe), TagSearchEntry(2, 302, sensitive)), 1, True, "白丝"
    )

    class MixedProvider(FakeProvider):
        async def get_recommended_artworks(self, *, limit):
            return [safe, sensitive]

    event = RecordingOneBotEvent()
    plugin = PixivLookupPlugin(object(), {
        "pixiv_refresh_token": "test-token",
        "sensitive_thumbnail_proxy_enabled": True,
        "r18_enabled": True,
    })
    plugin.provider = MixedProvider(safe, tag_page=page)
    plugin.image_proxy = FakeProxy()
    plugin.recall_manager = FakeRecall()

    results = [result async for result in plugin.pixiv_random(event, query)]

    assert results == []
    assert plugin.image_proxy.calls == [(1, "large")]
    (action, payload), = event.calls
    assert action == "send_group_forward_msg"
    segments = [segment for node in payload["messages"] for segment in node["data"]["content"]]
    assert sum(segment["type"] == "image" for segment in segments) == 1
    safe_detail = segments[-2]["data"]["text"]
    assert "作品 ID：301" in safe_detail
    assert "图片地址：https://i.pixiv.re/img-original/1_p0.jpg" in safe_detail
    assert "缩略图地址" not in safe_detail
    assert segments[-1]["type"] == "text"
    sensitive_detail = segments[-1]["data"]["text"]
    assert "作品 ID：302" in sensitive_detail
    assert sensitive_detail.splitlines()[-2:] == [
        "缩略图地址：https://i.pixiv.re/c/360x360/1_p0_square1200.jpg",
        "原图地址：https://i.pixiv.re/img-original/1_p0.jpg",
    ]
    if query == "2":
        assert len(payload["messages"]) == 2
        assert [segment["type"] for segment in payload["messages"][1]["data"]["content"]] == [
            "image", "text", "text"
        ]
    assert plugin.recall_manager.calls == [(event.bot, "88", "42", 120)]


@pytest.mark.anyio
@pytest.mark.parametrize("timeout", [False, True])
async def test_random_recallable_artworks_are_sent_in_one_forward_card(monkeypatch, timeout):
    from astrbot.api import logger

    console = []
    monkeypatch.setattr(random, "shuffle", lambda _: None)
    monkeypatch.setattr(logger, "info", console.append)
    monkeypatch.setattr(logger, "warning", console.append)

    class ActionFailed(Exception):
        result = {
            "status": "failed",
            "retcode": 100,
            "wording": "send reply 592 timed out after 15000 ms",
        }

    class ForwardBot:
        def __init__(self):
            self.calls = []

        async def call_action(self, action, **payload):
            self.calls.append((action, payload))
            if timeout:
                raise ActionFailed()
            return {"message_id": 88}

    class OneBotEvent(FakeEvent):
        def get_platform_name(self):
            return "aiocqhttp"

        def get_group_id(self):
            return "10001"

    class RecommendedProvider:
        async def get_recommended_artworks(self, *, limit):
            return [replace(make_artwork(Rating.R18), illust_id=i) for i in (100, 101)]

    event = OneBotEvent()
    event.bot = ForwardBot()
    plugin = PixivLookupPlugin(object(), {"pixiv_refresh_token": "test-token", "r18_enabled": True})
    plugin.recall_manager = FakeRecall()
    plugin.provider = RecommendedProvider()
    plugin.image_proxy = FakeProxy()
    plugin.file_logs = FakeLog()

    results = [result async for result in plugin.pixiv_random(event, "2")]

    request, outcome = [line for line in console if "send_id=" in line]
    send_id = next(field for field in request.split() if field.startswith("send_id="))
    assert send_id in outcome
    assert "node_count=2 node_fields=user_id,nickname,content" in request
    assert "image_bytes=5,5" in request
    assert "base64_images=2 url_images=0 base64_bytes=16" in request
    assert "target_suffix=***0001" in request
    for log in console:
        assert "base64://" not in log
        assert "https://" not in log
        assert "10001" not in log
    if timeout:
        assert "送达状态未知" in results[0]
        assert "OneBot 报告等待发送回复超时" in outcome
        assert 'wording="send reply 592 timed out after 15000 ms"' in outcome
        assert "adapter_reply_id=592 reported_timeout_ms=15000" in outcome
        failure = next(
            item[2] for item in plugin.file_logs.events if item[1] == "batch_message_send_failed"
        )
        assert failure["stage"] == "call_action"
        assert failure["send_id"] == send_id.removeprefix("send_id=")
        assert failure["reported_timeout_ms"] == 15000
    else:
        assert plugin.recall_manager.calls[0][1] == "88"
        assert "stage=confirmed" in outcome
        assert results == []
    (action, payload), = event.bot.calls
    assert action == "send_group_forward_msg"
    assert payload["group_id"] == 10001
    nodes = payload["messages"]
    header, artwork = nodes
    assert header["type"] == artwork["type"] == "node"
    (title,) = header["data"]["content"]
    assert title == {"type": "text", "data": {"text": "Pixiv 随机推荐 · 敏感随机作品"}}
    first_image, first_detail, second_image, second_detail = artwork["data"]["content"]
    assert first_image == second_image == {"type": "image", "data": {"file": "base64://aW1hZ2U="}}
    assert first_detail["type"] == second_detail["type"] == "text"
    assert "作品 ID：100" in first_detail["data"]["text"]
    assert "作品 ID：101" in second_detail["data"]["text"]


@pytest.mark.anyio
async def test_random_mixed_ratings_send_once_and_recall_the_whole_card(monkeypatch):
    monkeypatch.setattr(random, "shuffle", lambda _: None)

    class MixedProvider:
        async def get_recommended_artworks(self, *, limit):
            return [
                replace(make_artwork(), illust_id=301),
                replace(make_artwork(Rating.R18), illust_id=302),
            ]

    class Event(FakeEvent):
        def get_platform_name(self):
            return "test"

    plugin = PixivLookupPlugin(
        object(),
        {"pixiv_refresh_token": "test-token", "r18_enabled": True},
    )
    plugin.provider = MixedProvider()
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.pixiv_random(Event(), "2")]

    assert results == []
    assert len(plugin.sender.batch_calls) == 1
    header, items, as_forward = plugin.sender.batch_calls[0]
    assert "敏感随机作品" in header
    assert ["作品 ID：301" in item.info_text for item in items] == [True, False]
    assert "作品 ID：302" in items[1].info_text
    assert as_forward is True
    assert len(plugin.recall_manager.calls) == 1
    assert plugin.recall_manager.calls[0][1:] == ("91", "42", 120)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("rating", "r18_enabled", "r18g_enabled", "label"),
    [
        (Rating.SAFE, False, False, "全年龄随机作品"),
        (Rating.SAFE, True, False, "随机作品"),
        (Rating.SAFE, False, True, "随机作品"),
        (Rating.R18, True, False, "敏感随机作品"),
    ],
)
async def test_random_multi_yields_one_native_card(
    monkeypatch, rating, r18_enabled, r18g_enabled, label,
):
    from astrbot.api.message_components import Image, Nodes, Plain

    monkeypatch.setattr(random, "shuffle", lambda _: None)

    class RecommendedProvider:
        async def get_recommended_artworks(self, *, limit):
            return [replace(make_artwork(rating), illust_id=i) for i in (100, 101)]

    class Event(FakeEvent):
        def get_platform_name(self):
            return "aiocqhttp"

        def chain_result(self, chain):
            return chain

    umo = "onebot:GroupMessage:123"
    plugin = PixivLookupPlugin(
        object(),
        {
            "pixiv_refresh_token": "test-token",
            "r18_enabled": not r18_enabled,
            "r18g_enabled": not r18g_enabled,
            "session_policies": [{
                "sessions": [umo],
                "r18_enabled": r18_enabled,
                "r18g_enabled": r18g_enabled,
                "recall_enabled": False,
            }],
        },
    )
    plugin.provider = RecommendedProvider()
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()
    (chain,) = [result async for result in plugin.pixiv_random(Event(umo), "2")]
    (card,) = chain
    assert isinstance(card, Nodes)
    header, artwork = card.nodes
    assert len(header.content) == 1 and isinstance(header.content[0], Plain)
    assert header.content[0].text == f"Pixiv 随机推荐 · {label}"
    assert artwork.name == "PixivBot"
    first_image, first_detail, second_image, second_detail = artwork.content
    for picture in (first_image, second_image):
        assert isinstance(picture, Image)
        assert picture.file == "base64://aW1hZ2U="
    assert isinstance(first_detail, Plain) and "作品 ID：100" in first_detail.text
    assert isinstance(second_detail, Plain) and "作品 ID：101" in second_detail.text
    assert not plugin.sender.batch_calls


@pytest.mark.anyio
async def test_phelp_lists_all_commands_formats_and_active_custom_names():
    plugin = PixivLookupPlugin(
        object(),
        {"artist_max_results": 15, "random_query": {"random_max_results": 3}},
    )
    plugin._active_commands.update(
        {
            "random": "random",
            "artwork": "pixiv",
            "artist": "artist",
            "tag": "tag",
        },
    )
    event = FakeEvent()

    results = [item async for item in plugin.pixiv_help(event)]

    assert event.stopped
    assert len(results) == 1
    help_text = results[0]
    assert f"Pixiv 查询 {PLUGIN_VERSION} 指令帮助" in help_text
    assert "/random [数量]（随机推荐，范围 1-3）" in help_text
    assert "/random <关键词> [数量]（关键词搜索，数量范围 1-3）" in help_text
    assert "/pixiv <作品ID> [图片页码]" in help_text
    assert "/artist <画师ID> [数量或排名] [1|0]" in help_text
    assert "当前上限为 15" in help_text
    assert "/tag <标签...> [数量或排名] [1|0] [搜索页]" in help_text
    assert "每个搜索页最多 60 项" in help_text
    assert '/tag "black hair"' in help_text
    assert "/phelp" in help_text
    assert "/pixiv <作品ID> <图片页码>" in help_text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", []),
        ("2", ["随机推荐请求 2 张，已确认发送 1 张。 分级或屏蔽词规则跳过 1 张。"]),
    ],
)
async def test_random_reports_filtered_candidates_only_if_short(monkeypatch, query, expected):
    monkeypatch.setattr(random, "shuffle", lambda _: None)

    class RecommendedProvider:
        async def get_recommended_artworks(self, *, limit):
            return [replace(make_artwork(Rating.R18), illust_id=301), make_artwork()]

    event = RecordingOneBotEvent()
    plugin = PixivLookupPlugin(
        object(),
        {"pixiv_refresh_token": "test-token", "send_as_forward": False},
    )
    plugin.provider = RecommendedProvider()
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [result async for result in plugin.pixiv_random(event, query)]

    assert results == expected
    (_, items, _), = plugin.sender.batch_calls
    assert len(items) == 1
    assert "作品 ID：123" in items[0].info_text


@pytest.mark.anyio
async def test_random_rejects_count_above_configured_limit_before_fetching():
    plugin = PixivLookupPlugin(
        object(),
        {"pixiv_refresh_token": "test-token", "random_query": {"random_max_results": 3}},
    )
    plugin.provider = object()
    plugin.image_proxy = FakeProxy()
    event = FakeEvent()

    results = [item async for item in plugin.pixiv_random(event, "4")]

    assert event.stopped
    assert results == ["随机取图数量范围为 1-3。"]


@pytest.mark.anyio
async def test_page_out_of_range_returns_actual_total():
    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = FakeProvider(make_artwork())
    plugin.image_proxy = FakeProxy()
    event = FakeEvent()
    results = [item async for item in plugin.pixiv_lookup(event, "123 3")]
    assert results == ["该作品共有 2 幅，页码 3 超出范围。"]


@pytest.mark.anyio
async def test_r18_default_block_and_enabled_120_second_recall():
    event = FakeEvent()
    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = FakeProvider(make_artwork(Rating.R18))
    plugin.image_proxy = FakeProxy()
    blocked = [item async for item in plugin.pixiv_lookup(event, "123")]
    assert blocked and "不能发送" in blocked[0]

    plugin.config = {
        "r18_enabled": True,
        "r18_recall_seconds": 120,
        "send_as_forward": True,
        "image_size": "large",
    }
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()
    sent = [item async for item in plugin.pixiv_lookup(event, "123 2")]
    assert sent == []
    assert plugin.sender.calls == [("", True)]
    assert plugin.recall_manager.calls[0][1:] == ("88", "42", 120)


@pytest.mark.anyio
async def test_pi_r18g_is_controlled_only_by_r18g_switch():
    event = FakeEvent()
    plugin = PixivLookupPlugin(object(), {"r18_enabled": True, "r18g_enabled": False})
    plugin.provider = FakeProvider(make_artwork(Rating.R18G))
    plugin.image_proxy = FakeProxy()
    blocked = [item async for item in plugin.pixiv_lookup(event, "123")]
    assert blocked and "R18G 开关未开启" in blocked[0]

    plugin.config = {
        "r18_enabled": False,
        "r18g_enabled": True,
        "r18_recall_seconds": 120,
    }
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()
    sent = [item async for item in plugin.pixiv_lookup(event, "123")]
    assert sent == []
    assert plugin.recall_manager.calls[0][1:] == ("88", "42", 120)


@pytest.mark.anyio
async def test_artist_latest_keeps_shortage_and_blocked_items_without_replacement():
    safe = replace(make_artwork(), illust_id=101)
    r18 = replace(make_artwork(Rating.R18), illust_id=102)
    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = FakeProvider(safe, make_artist_works(safe, r18))
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 3")]

    assert len(plugin.sender.batch_calls) == 1
    assert len(plugin.sender.batch_calls[0][1]) == 1
    assert "全年龄作品" in plugin.sender.batch_calls[0][0]
    assert results and "请求 3 个作品，当前只有 2 个" in results[0]
    assert "102（R-18）" in results[0]


@pytest.mark.anyio
@pytest.mark.parametrize(("query", "query_text"), [("42", "最新 1 个"), ("42 1 0", "第 1 个最新")])
async def test_single_blocked_artist_work_still_returns_artist_profile(query, query_text):
    r18 = replace(make_artwork(Rating.R18), illust_id=150)
    plugin = PixivLookupPlugin(object(), {"r18_enabled": False})
    plugin.provider = FakeProvider(r18, make_artist_works(r18))
    proxy = FakeProxy()
    plugin.image_proxy = proxy
    plugin.sender = FakeSender()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), query)]

    assert len(results) == 1
    assert "画师：画师（ID 42，账号 artist）" in results[0]
    assert query_text in results[0]
    assert "因分级或屏蔽词设置跳过：150（R-18）" in results[0]
    assert proxy.calls == []
    assert plugin.sender.batch_calls == []


@pytest.mark.anyio
async def test_all_blocked_artist_works_still_return_artist_profile():
    r18 = replace(make_artwork(Rating.R18), illust_id=160)
    r18g = replace(make_artwork(Rating.R18G), illust_id=161)
    plugin = PixivLookupPlugin(
        object(),
        {"r18_enabled": False, "r18g_enabled": False},
    )
    plugin.provider = FakeProvider(r18, make_artist_works(r18, r18g))
    proxy = FakeProxy()
    plugin.image_proxy = proxy
    plugin.sender = FakeSender()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 2")]

    assert len(results) == 1
    assert "画师：画师（ID 42，账号 artist）" in results[0]
    assert "查询：最新 2 个插画/动图作品" in results[0]
    assert "160（R-18）" in results[0]
    assert "161（R-18G）" in results[0]
    assert proxy.calls == []
    assert plugin.sender.batch_calls == []


@pytest.mark.anyio
async def test_artist_pick_r18g_uses_independent_switch_and_recalls_batch():
    safe = replace(make_artwork(), illust_id=201)
    r18g = replace(make_artwork(Rating.R18G), illust_id=202)
    plugin = PixivLookupPlugin(
        object(),
        {"r18_enabled": False, "r18g_enabled": True, "r18_recall_seconds": 120},
    )
    plugin.provider = FakeProvider(safe, make_artist_works(safe, r18g))
    proxy = FakeProxy()
    plugin.image_proxy = proxy
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 2 0")]

    assert results == []
    assert proxy.calls == [(1, "large")]
    header, items, as_forward = plugin.sender.batch_calls[0]
    assert "敏感作品" in header and as_forward is True
    assert "实际搜索：画师 ID 42" in items[0].info_text
    assert "作品 ID：202" in items[0].info_text
    assert plugin.recall_manager.calls[0][1:] == ("91", "42", 120)


@pytest.mark.anyio
async def test_artist_allowed_safe_and_sensitive_items_share_one_recalled_message():
    safe = replace(make_artwork(), illust_id=210)
    r18 = replace(make_artwork(Rating.R18), illust_id=211)
    plugin = PixivLookupPlugin(object(), {"r18_enabled": True})
    plugin.provider = FakeProvider(safe, make_artist_works(safe, r18))
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 2")]

    assert results == []
    assert len(plugin.sender.batch_calls) == 1
    header, items, as_forward = plugin.sender.batch_calls[0]
    assert "敏感作品" in header
    assert ["作品 ID：210" in item.info_text for item in items] == [True, False]
    assert "作品 ID：211" in items[1].info_text
    assert as_forward is True
    assert plugin.recall_manager.calls[0][1:] == ("91", "42", 120)


@pytest.mark.anyio
async def test_artist_pick_out_of_range_reports_visible_count_without_sending():
    safe = replace(make_artwork(), illust_id=220)
    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = FakeProvider(safe, make_artist_works(safe))
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 pick 3")]

    assert results == ["该画师当前只有 1 个可见的插画/动图作品，无法返回第 3 个最新作品。"]
    assert plugin.sender.batch_calls == []


@pytest.mark.anyio
async def test_artist_pick_position_is_not_limited_by_latest_maximum():
    artwork = replace(make_artwork(), illust_id=313)
    works = ArtistWorks(
        profile=ArtistProfile(42, "画师", "artist", 20),
        entries=(ArtistArtworkEntry(13, artwork.illust_id, artwork),),
        exhausted=False,
    )
    provider = FakeProvider(artwork, works)
    plugin = PixivLookupPlugin(object(), {"artist_max_results": 10})
    plugin.provider = provider
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 13 0")]

    assert results == []
    assert provider.artist_calls == [(42, 1, 13)]
    assert "作品 ID：313" in plugin.sender.batch_calls[0][1][0].info_text


@pytest.mark.anyio
async def test_artist_latest_uses_configured_maximum():
    plugin = PixivLookupPlugin(object(), {"artist_max_results": 15})

    rejected = [item async for item in plugin.artist_lookup(FakeEvent(), "42 16 1")]

    assert rejected and "1-15" in rejected[0]


@pytest.mark.anyio
async def test_tag_lookup_uses_aliases_search_page_and_sends_first_artwork_page():
    artwork = replace(make_artwork(), illust_id=701)
    page = TagSearchPage(
        entries=(TagSearchEntry(1, artwork.illust_id, artwork),),
        page=2,
        exhausted=True,
        used_search_word="黒髪",
    )
    provider = FakeProvider(artwork, tag_page=page)
    plugin = PixivLookupPlugin(object(), {"tag_translate_enabled": True})
    plugin.provider = provider
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.tag_lookup(FakeEvent(), "黑发 1 2")]

    assert len(results) == 1
    assert "未填写模式参数" in results[0]
    assert provider.tag_calls == [
        (
            "黒髪 500users入り",
            {
                "page": 2,
                "search_target": "partial_match_for_tags",
                "sort": "date_desc",
                "allow_ai": False,
                "excluded_tags": (),
            },
        ),
    ]
    assert plugin.image_proxy.calls == [(1, "large")]
    assert "实际搜索词：黒髪" in plugin.sender.batch_calls[0][0]
    assert "搜索页：第 2 页" in plugin.sender.batch_calls[0][0]


@pytest.mark.anyio
async def test_tag_lookup_randomly_selects_one_entry_allowed_by_session_policy(monkeypatch):
    first = replace(make_artwork(), illust_id=701)
    second = replace(make_artwork(), illust_id=702)
    r18 = replace(make_artwork(Rating.R18), illust_id=703)
    blocked = replace(make_artwork(), illust_id=704, tags=("猫",))
    page = TagSearchPage(
        tuple(
            TagSearchEntry(index, artwork.illust_id, artwork)
            for index, artwork in enumerate((first, second, r18, blocked), 1)
        ),
        1,
        True,
        "黑发",
    )
    umo = "onebot:GroupMessage:123"
    plugin = PixivLookupPlugin(
        object(),
        {"session_policies": [{"sessions": [umo], "r18_enabled": False, "custom_terms": ["猫"]}]},
    )
    plugin.provider = FakeProvider(first, tag_page=page)
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    def select_last(candidates, count):
        assert [artwork.illust_id for _, artwork in candidates] == [701, 702]
        assert count == 1
        return candidates[-1:]

    monkeypatch.setattr("astrbot_plugin_pixiv_lookup_claydeck.main.random.sample", select_last)

    results = [item async for item in plugin.tag_lookup(FakeEvent(umo), "黑发")]

    assert results == []
    assert plugin.provider.tag_calls[0][1]["page"] == 1
    assert len(plugin.image_proxy.calls) == 1
    (header, items, _), = plugin.sender.batch_calls
    assert "模式：随机抽取" in header
    assert len(items) == 1
    assert "作品 ID：702" in items[0].info_text


@pytest.mark.anyio
async def test_tag_lookup_all_blocked_returns_tag_summary_without_image():
    artwork = replace(make_artwork(Rating.R18), illust_id=702)
    page = TagSearchPage((TagSearchEntry(1, 702, artwork),), 1, True, "黒髪")
    plugin = PixivLookupPlugin(object(), {"r18_enabled": False})
    plugin.provider = FakeProvider(artwork, tag_page=page)
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.tag_lookup(FakeEvent(), "黑发")]

    assert len(results) == 1
    assert "标签：黑发" in results[0]
    assert "实际搜索词：黒髪" in results[0]
    assert "标签查询提示" in results[0]
    assert "因分级或屏蔽词设置跳过：702（R-18）" in results[0]
    assert plugin.image_proxy.calls == []
    assert plugin.sender.batch_calls == []


@pytest.mark.anyio
async def test_tag_sensitive_batch_failure_without_message_id_reports_unknown_state():
    artwork = replace(make_artwork(Rating.R18), illust_id=706)
    page = TagSearchPage((TagSearchEntry(1, 706, artwork),), 1, True, "兔耳")

    class FailedSender(FakeSender):
        async def send_artworks(self, event, header, items, *, as_forward):
            raise BatchMessageSendError("OneBot 批量发送图片失败") from TimeoutError

    plugin = PixivLookupPlugin(object(), {"r18_enabled": True})
    plugin.provider = FakeProvider(artwork, tag_page=page)
    plugin.image_proxy = FakeProxy()
    plugin.sender = FailedSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.tag_lookup(FakeEvent(), "兔耳")]

    assert len(results) == 1
    assert "敏感作品发送超时，送达状态未知" in results[0]
    assert "未取得消息 ID，无法安排自动撤回" in results[0]
    assert "仅部分发送成功" not in results[0]
    assert plugin.recall_manager.calls == []


def test_batch_failure_with_confirmed_message_id_reports_partial_unknown_state():
    text = PixivLookupPlugin._batch_send_failure_text(
        "敏感作品",
        ("123",),
        sensitive=True,
    )

    assert "仅部分确认发送成功" in text
    assert "未能自动撤回" in text


@pytest.mark.anyio
async def test_tag_popular_sort_falls_back_to_users_tag():
    artwork = replace(make_artwork(), illust_id=703)
    page = TagSearchPage((TagSearchEntry(1, 703, artwork),), 1, True, "黒髪 500users入り")

    class PopularProvider(FakeProvider):
        async def search_tag_page(self, word, **kwargs):
            self.tag_calls.append((word, kwargs))
            if kwargs["sort"] == "popular_desc":
                raise ProviderError("需要会员")
            return page

    provider = PopularProvider(artwork)
    plugin = PixivLookupPlugin(
        object(),
        {
            "tag_sort": "popular_desc",
            "tag_popular_fallback_enabled": True,
            "tag_popular_bookmark_threshold": 500,
        },
    )
    plugin.provider = provider
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.tag_lookup(FakeEvent(), "黑发")]

    assert len(provider.tag_calls) == 2
    assert provider.tag_calls[0][0] == "黒髪 500users入り"
    assert provider.tag_calls[0][1]["sort"] == "popular_desc"
    assert provider.tag_calls[1][0] == "黒髪 500users入り"
    assert provider.tag_calls[1][1]["sort"] == "date_desc"
    assert results and "官方热门排序不可用" in results[0]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("config", "raw_query", "expected_word"),
    [
        (
            {
                "tag_popular_fallback_enabled": True,
                "tag_popular_bookmark_threshold": 1000,
            },
            "黑发",
            "黒髪 1000users入り",
        ),
        (
            {
                "tag_popular_fallback_enabled": True,
                "tag_popular_bookmark_threshold": 500,
            },
            "黑发 1000users入り",
            "黒髪 1000users入り",
        ),
        (
            {"tag_popular_fallback_enabled": False},
            "黑发",
            "黒髪",
        ),
    ],
)
async def test_tag_users_tag_is_appended_as_a_separate_search_tag(
    config,
    raw_query,
    expected_word,
):
    artwork = replace(make_artwork(), illust_id=704)
    page = TagSearchPage(
        (TagSearchEntry(1, 704, artwork),),
        1,
        True,
        expected_word,
    )
    provider = FakeProvider(artwork, tag_page=page)
    plugin = PixivLookupPlugin(object(), config)
    plugin.provider = provider
    plugin.image_proxy = FakeProxy()
    plugin.sender = FakeSender()

    results = [item async for item in plugin.tag_lookup(FakeEvent(), raw_query)]

    assert results == []
    assert provider.tag_calls[0][0] == expected_word
    assert f"实际搜索词：{expected_word}" in plugin.sender.batch_calls[0][0]


@pytest.mark.anyio
async def test_artist_metadata_and_download_failures_do_not_hide_successful_items():
    failed_download = replace(
        make_artwork(),
        illust_id=301,
        pages=(ArtworkPage(1, {"large": "https://i.pximg.net/fail.jpg"}),),
    )
    safe = replace(make_artwork(), illust_id=302)
    works = ArtistWorks(
        profile=ArtistProfile(42, "画师", "artist"),
        entries=(
            ArtistArtworkEntry(1, 300, None),
            ArtistArtworkEntry(2, 301, failed_download),
            ArtistArtworkEntry(3, 302, safe),
        ),
        exhausted=True,
    )

    class PartialProxy(FakeProxy):
        async def fetch(self, page, quality):
            if page.urls["large"].endswith("fail.jpg"):
                raise ImageDownloadError("failed")
            return await super().fetch(page, quality)

    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = FakeProvider(safe, works)
    plugin.image_proxy = PartialProxy()
    plugin.sender = FakeSender()
    plugin.recall_manager = FakeRecall()

    results = [item async for item in plugin.artist_lookup(FakeEvent(), "42 latest 3")]

    assert len(plugin.sender.batch_calls[0][1]) == 1
    assert "元数据异常：300" in results[0]
    assert "图片下载失败：301" in results[0]


@pytest.mark.anyio
async def test_terminate_closes_resources_and_removes_command_record(monkeypatch):
    deleted = []

    class FakeDatabase:
        async def delete_command_configs(self, names):
            deleted.extend(names)

    class ClosableLog(FakeLog):
        def __init__(self):
            super().__init__()
            self.closed = False

        async def close(self):
            self.closed = True

    core = sys.modules["astrbot.core"]
    monkeypatch.setattr(core, "db_helper", FakeDatabase(), raising=False)
    provider = FakeProvider(make_artwork())
    proxy = FakeProxy()
    recall = FakeRecall()
    logs = ClosableLog()
    plugin = PixivLookupPlugin(object(), {})
    plugin.provider = provider
    plugin.image_proxy = proxy
    plugin.recall_manager = recall
    plugin.file_logs = logs
    artwork_handler = plugin._handler_full_name(PixivLookupPlugin.pixiv_lookup)
    artist_handler = plugin._handler_full_name(PixivLookupPlugin.artist_lookup)
    tag_handler = plugin._handler_full_name(PixivLookupPlugin.tag_lookup)
    plugin._command_records = {artwork_handler, artist_handler, tag_handler}

    await plugin.terminate()

    assert recall.calls == [("shutdown",)]
    assert provider.closed and proxy.closed and logs.closed
    assert deleted == sorted([artwork_handler, artist_handler, tag_handler])
    assert plugin.provider is None
    assert plugin.image_proxy is None
    assert plugin.recall_manager is None
    assert plugin.file_logs is None


@pytest.mark.anyio
async def test_tag_lookup_asks_user_to_resolve_ambiguous_translation():
    from astrbot_plugin_pixiv_lookup_claydeck.online_tag_aliases import (
        AmbiguousTagAliasError,
    )

    class AmbiguousAliases:
        def translate(self, tag):
            raise AmbiguousTagAliasError(
                tag, (("候选标签一", "first tag"), ("候选标签二", "second tag"))
            )

    provider = FakeProvider(make_artwork())
    plugin = PixivLookupPlugin(object(), {"tag_translate_enabled": True})
    plugin.tag_alias_provider = AmbiguousAliases()
    plugin.provider = provider
    plugin.image_proxy = FakeProxy()
    result = [item async for item in plugin.tag_lookup(FakeEvent(), "有歧义的译名")]

    assert len(result) == 1
    assert "候选标签一" in result[0]
    assert "候选标签二" in result[0]
    assert "完整标签重新查询" in result[0]
    assert provider.tag_calls == []
