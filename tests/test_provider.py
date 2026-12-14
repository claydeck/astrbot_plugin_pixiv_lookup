from __future__ import annotations

import asyncio
import sys
from importlib.util import module_from_spec, spec_from_file_location

import pytest
from astrbot_plugin_pixiv_lookup_claydeck import provider as provider_module
from astrbot_plugin_pixiv_lookup_claydeck.exceptions import (
    ArtistNotFoundError,
    ArtworkNotFoundError,
    ConfigurationError,
    MetadataError,
    ProviderError,
)
from astrbot_plugin_pixiv_lookup_claydeck.models import Rating
from astrbot_plugin_pixiv_lookup_claydeck.provider import (
    PixivProvider,
    classify_rating,
    clean_caption,
    parse_artwork,
)


def use_api(provider, api):
    """Attach a fake API with an unexpired token for provider operation tests."""
    provider._api = api
    provider._token_expires_at = float("inf")
    return provider


def single_illust(**overrides):
    data = {
        "id": 123456,
        "title": "测试作品",
        "type": "illust",
        "x_restrict": 0,
        "caption": "<p>第一行<br>第二行 &amp; 更多</p>",
        "create_date": "2026-07-28T08:00:00+00:00",
        "page_count": 1,
        "width": 1600,
        "height": 900,
        "user": {"id": 42, "name": "作者", "account": "artist"},
        "tags": [{"name": "风景"}],
        "image_urls": {
            "large": "https://i.pximg.net/img-original/test_large.jpg",
            "medium": "https://i.pximg.net/img-original/test_medium.jpg",
        },
        "meta_single_page": {
            "original_image_url": "https://i.pximg.net/img-original/test.jpg",
        },
    }
    data.update(overrides)
    return data


def test_parse_single_artwork_and_clean_caption():
    artwork = parse_artwork(single_illust())
    assert artwork.illust_id == 123456
    assert artwork.rating is Rating.SAFE
    assert artwork.page_count == 1
    assert artwork.pages[0].urls["original"].endswith("test.jpg")
    assert artwork.caption == "第一行\n第二行 & 更多"


def test_parse_multi_page_artwork():
    pages = [
        {"image_urls": {"large": f"https://i.pximg.net/p{i}.jpg"}}
        for i in range(3)
    ]
    artwork = parse_artwork(single_illust(page_count=3, meta_pages=pages))
    assert artwork.page_count == 3
    assert artwork.pages[2].index == 3
    assert artwork.pages[2].urls["large"].endswith("p2.jpg")


def test_incomplete_multi_page_is_rejected():
    with pytest.raises(MetadataError):
        parse_artwork(single_illust(page_count=2, meta_pages=[]))


def test_missing_optional_fields_use_stable_fallbacks():
    artwork = parse_artwork(
        {
            "id": 7,
            "x_restrict": 0,
            "image_urls": {"large": "https://i.pximg.net/7.jpg"},
        }
    )
    assert artwork.title == "未命名作品"
    assert artwork.author_name == "未知作者"
    assert artwork.author_id is None
    assert artwork.page_count == 1


def test_missing_id_is_rejected():
    with pytest.raises(MetadataError):
        parse_artwork({"x_restrict": 0, "image_urls": {"large": "https://i.pximg.net/7.jpg"}})


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, Rating.SAFE), (1, Rating.R18), (2, Rating.R18G), (9, Rating.UNKNOWN)],
)
def test_x_restrict_is_authoritative(value, expected):
    assert classify_rating({"x_restrict": value}, ("R-18G",)) is expected


def test_tags_only_classify_when_x_restrict_is_missing():
    assert classify_rating({}, ("R-18",)) is Rating.R18
    assert classify_rating({}, ("R-18G",)) is Rating.R18G
    assert classify_rating({}, ("风景",)) is Rating.UNKNOWN


def test_caption_has_length_limit():
    assert clean_caption("a" * 1000, limit=20) == "a" * 19 + "..."


def test_provider_import_exposes_missing_dependency_for_astrbot(monkeypatch):
    monkeypatch.setitem(sys.modules, "pixivpy_async", None)
    spec = spec_from_file_location(
        f"{provider_module.__package__}._provider_dependency_check", provider_module.__file__
    )
    assert spec is not None and spec.loader is not None

    with pytest.raises(ModuleNotFoundError) as error:
        spec.loader.exec_module(module_from_spec(spec))

    assert error.value.name == "pixivpy_async"


@pytest.mark.anyio
async def test_provider_login_detail_proxy_and_close(monkeypatch):
    instances = []

    class FakeAPI:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.login_token = None
            self.closed = False
            instances.append(self)

        async def login(self, refresh_token):
            self.login_token = refresh_token

        async def illust_detail(self, illust_id):
            return {"illust": single_illust(id=illust_id)}

        async def close(self):
            self.closed = True

    monkeypatch.setattr(provider_module, "AppPixivAPI", FakeAPI)

    provider = PixivProvider("secret-token", "http://127.0.0.1:7890", 1)
    artwork = await provider.get_artwork(765)
    assert artwork.illust_id == 765
    assert instances[0].kwargs == {"proxy": "http://127.0.0.1:7890"}
    assert instances[0].login_token == "secret-token"
    await provider.close()
    assert instances[0].closed


@pytest.mark.anyio
async def test_provider_refreshes_token_before_expiry_and_persists_rotation(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(provider_module.time, "monotonic", lambda: now[0])
    persisted = []

    class RefreshAPI:
        def __init__(self):
            self.refresh_token = None
            self.login_calls = []

        async def login(self, refresh_token):
            self.login_calls.append(refresh_token)
            self.refresh_token = "rotated-token"
            return {"response": {"expires_in": 3600, "refresh_token": self.refresh_token}}

    api = RefreshAPI()
    provider = PixivProvider("original-token", "", 1, on_refresh_token=persisted.append)
    provider._api = api
    provider._token_expires_at = 99.0

    first, second = await asyncio.gather(provider._get_api(), provider._get_api())

    assert first is api and second is api
    assert api.login_calls == ["original-token"]
    assert provider.refresh_token == "rotated-token"
    assert persisted == ["rotated-token"]
    assert provider._token_expires_at == 100.0 + 3600 - 300


@pytest.mark.anyio
async def test_provider_requires_token_and_valid_http_proxy():
    with pytest.raises(ConfigurationError):
        await PixivProvider("", "", 1).get_artwork(1)

    with pytest.raises(ConfigurationError, match="http"):
        await PixivProvider("token", "socks5://127.0.0.1:1080", 1).get_artwork(1)


@pytest.mark.anyio
async def test_provider_maps_timeout_not_found_and_bad_response():
    provider = PixivProvider("token", "", 0.001)

    class TimeoutAPI:
        async def illust_detail(self, illust_id):
            await asyncio.Event().wait()

    use_api(provider, TimeoutAPI())
    with pytest.raises(ProviderError, match="超时"):
        await provider.get_artwork(1)

    class NotFoundAPI:
        async def illust_detail(self, illust_id):
            return {"error": {"message": "not found"}}

    use_api(provider, NotFoundAPI())
    with pytest.raises(ArtworkNotFoundError):
        await provider.get_artwork(1)

    class InvalidAPI:
        async def illust_detail(self, illust_id):
            return []

    use_api(provider, InvalidAPI())
    with pytest.raises(ProviderError, match="格式"):
        await provider.get_artwork(1)


@pytest.mark.anyio
async def test_artist_provider_filters_manga_deduplicates_and_paginates():
    calls = []

    class ArtistAPI:
        async def user_detail(self, artist_id):
            return {
                "user": {"id": artist_id, "name": "画师", "account": "artist"},
            }

        async def user_illusts(self, **kwargs):
            calls.append(kwargs)
            if "offset" not in kwargs:
                first = single_illust(id=1)
                return {
                    "illusts": [
                        single_illust(id=99, type="manga"),
                        first,
                        dict(first),
                    ],
                    "next_url": "https://app-api.pixiv.net/v1/user/illusts?offset=30",
                }
            return {
                "illusts": [
                    single_illust(id=2, type="ugoira"),
                    {"id": 3, "type": "illust", "x_restrict": 0},
                ],
                "next_url": None,
            }

    provider = PixivProvider("token", "", 1)
    use_api(provider, ArtistAPI())
    result = await provider.get_artist_artworks(42, 3)

    assert result.profile.user_id == 42
    assert result.profile.name == "画师"
    assert [entry.illust_id for entry in result.entries] == [1, 2, 3]
    assert result.entries[1].artwork.artwork_type == "ugoira"
    assert result.entries[2].artwork is None
    assert result.entries[0].artwork.translated_tags == ()
    assert calls == [
        {"user_id": 42, "type": "illust"},
        {"user_id": 42, "type": "illust", "offset": 30},
    ]


@pytest.mark.anyio
async def test_artist_provider_pick_starts_at_requested_position():
    calls = []

    class ArtistAPI:
        async def user_detail(self, artist_id):
            return {
                "user": {"id": artist_id, "name": "画师", "account": "artist"},
                "profile": {"total_illusts": 30},
            }

        async def user_illusts(self, **kwargs):
            calls.append(kwargs)
            return {"illusts": [single_illust(id=13)], "next_url": None}

    provider = PixivProvider("token", "", 1)
    use_api(provider, ArtistAPI())
    result = await provider.get_artist_artworks(42, 1, start_position=13)

    assert calls == [{"user_id": 42, "type": "illust", "offset": 12}]
    assert result.profile.total_illusts == 30
    assert len(result.entries) == 1
    assert result.entries[0].position == 13
    assert result.entries[0].illust_id == 13


@pytest.mark.anyio
async def test_tag_provider_builds_search_payload_and_filters_ai_and_excluded_tags():
    calls = []

    class TagAPI:
        async def search_illust(self, *args, **kwargs):
            calls.append((args, kwargs))
            if kwargs["offset"] == 90:
                return {
                    "illusts": [
                        single_illust(id=4, type="manga"),
                        single_illust(id=5, type="ugoira"),
                    ],
                    "next_url": "https://app-api.pixiv.net/v1/search/illust?offset=120",
                }
            return {
                "illusts": [
                    single_illust(id=1, tags=[{"name": "黑髮", "translated_name": "black hair"}]),
                    single_illust(id=2, illust_ai_type=2),
                    single_illust(id=3, tags=[{"name": "R18"}]),
                    single_illust(id=4, type="manga"),
                ],
                "next_url": "https://app-api.pixiv.net/v1/search/illust?offset=60",
            }

    provider = PixivProvider("token", "", 1)
    use_api(provider, TagAPI())
    result = await provider.search_tag_page(
        "黑髮",
        page=2,
        search_target="exact_match_for_tags",
        sort="date_asc",
        allow_ai=False,
        excluded_tags=("R18",),
    )

    assert calls == [
        (
            ("黑髮",),
            {
                    "search_target": "exact_match_for_tags",
                    "sort": "date_asc",
                    "offset": 60,
                },
            ),
        (
            ("黑髮",),
            {
                "search_target": "exact_match_for_tags",
                "sort": "date_asc",
                "offset": 90,
            },
        ),
    ]
    assert [entry.illust_id for entry in result.entries] == [1, 4, 5]
    assert [entry.position for entry in result.entries] == [1, 2, 3]
    assert result.page == 2 and not result.exhausted


@pytest.mark.anyio
async def test_tag_provider_combines_two_api_batches_into_sixty_item_page():
    offsets = []

    class TagAPI:
        async def search_illust(self, *args, **kwargs):
            offset = kwargs["offset"]
            offsets.append(offset)
            start = 1 if offset is None else offset + 1
            return {
                "illusts": [single_illust(id=value) for value in range(start, start + 30)],
                "next_url": (
                    "https://app-api.pixiv.net/v1/search/illust?offset="
                    f"{start + 29}"
                ),
            }

    provider = PixivProvider("token", "", 1)
    use_api(provider, TagAPI())
    result = await provider.search_tag_page(
        "风景",
        page=1,
        search_target="partial_match_for_tags",
        sort="date_desc",
        allow_ai=True,
    )

    assert offsets == [None, 30]
    assert len(result.entries) == 60
    assert result.entries[0].illust_id == 1
    assert result.entries[-1].illust_id == 60
    assert result.entries[-1].position == 60
    assert not result.exhausted


@pytest.mark.anyio
async def test_tag_provider_allows_ai_when_enabled():
    class TagAPI:
        async def search_illust(self, *args, **kwargs):
            return {
                "illusts": [single_illust(id=1, illust_ai_type=2)],
                "next_url": None,
            }

    provider = PixivProvider("token", "", 1)
    use_api(provider, TagAPI())
    result = await provider.search_tag_page(
        "AI",
        page=1,
        search_target="partial_match_for_tags",
        sort="date_desc",
        allow_ai=True,
    )
    assert [entry.illust_id for entry in result.entries] == [1]


@pytest.mark.anyio
async def test_artist_provider_empty_not_found_timeout_and_bad_list():
    provider = PixivProvider("token", "", 0.001)

    class EmptyAPI:
        async def user_detail(self, artist_id):
            return {"user": {"id": artist_id, "name": "画师"}}

        async def user_illusts(self, **kwargs):
            return {"illusts": [], "next_url": None}

    use_api(provider, EmptyAPI())
    empty = await provider.get_artist_artworks(42, 10)
    assert empty.entries == () and empty.exhausted

    class NotFoundAPI:
        async def user_detail(self, artist_id):
            return {"error": {"message": "not found"}}

    use_api(provider, NotFoundAPI())
    with pytest.raises(ArtistNotFoundError):
        await provider.get_artist_artworks(42, 1)

    class TimeoutAPI:
        async def user_detail(self, artist_id):
            await asyncio.Event().wait()

    use_api(provider, TimeoutAPI())
    with pytest.raises(ProviderError, match="超时"):
        await provider.get_artist_artworks(42, 1)

    class BadListAPI(EmptyAPI):
        async def user_illusts(self, **kwargs):
            return {"illusts": None}

    use_api(provider, BadListAPI())
    with pytest.raises(ProviderError, match="列表格式"):
        await provider.get_artist_artworks(42, 1)
