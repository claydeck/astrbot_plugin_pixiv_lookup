from __future__ import annotations

import pytest
from astrbot_plugin_pixiv_lookup_claydeck.models import Artwork, ArtworkPage, Rating
from astrbot_plugin_pixiv_lookup_claydeck.session_policy import resolve_session_policy


def artwork(*, rating=Rating.SAFE, tags=("猫",), translated_tags=("cat",), title="作品"):
    return Artwork(
        illust_id=1,
        title=title,
        author_name="作者",
        author_id=1,
        author_account="author",
        create_date="",
        artwork_type="illust",
        caption="简介词",
        tags=tags,
        rating=rating,
        width=100,
        height=100,
        pages=(ArtworkPage(1, {}),),
        translated_tags=translated_tags,
    )


def test_resolves_distinct_policies_by_complete_umo_and_inherits_global_defaults():
    config = {
        "global_settings": {"r18_enabled": True, "r18g_enabled": False, "r18_recall_seconds": 45},
        "session_policies": [
            {
                "sessions": ["onebot:GroupMessage:123"],
                "r18_enabled": False,
                "r18g_enabled": True,
                "recall_enabled": False,
                "recall_seconds": 60,
                "custom_terms": ["猫"],
            }
        ],
    }
    grouped = resolve_session_policy(config, "onebot:GroupMessage:123")
    other = resolve_session_policy(config, "onebot:GroupMessage:456")
    assert (
        grouped.r18_enabled,
        grouped.r18g_enabled,
        grouped.recall_enabled,
        grouped.recall_seconds,
    ) == (False, True, False, 60)
    assert (
        other.r18_enabled,
        other.r18g_enabled,
        other.recall_enabled,
        other.recall_seconds,
    ) == (True, False, True, 45)


def test_global_and_group_terms_stack_and_match_source_or_translation_tags():
    policy = resolve_session_policy(
        {
            "global_settings": {"global_safety_terms": ["blocked"]},
            "session_policies": [{"sessions": ["u"], "custom_terms": ["猫"]}],
        },
        "u",
    )
    blocked = policy.rejection_reason(artwork(tags=("blocked",), translated_tags=()))
    assert "blocked" in (blocked or "")
    assert "猫" in (policy.rejection_reason(artwork()) or "")
    assert policy.rejection_reason(artwork(tags=("狗",), translated_tags=("dog",))) is None


def test_strict_mode_checks_title_but_not_caption_and_unknown_rating_stays_blocked():
    policy = resolve_session_policy(
        {
            "global_settings": {
                "global_safety_terms": ["blocked"],
                "keyword_match_mode": "严格",
                "r18_enabled": True,
            },
        },
        "u",
    )
    assert policy.rejection_reason(artwork(tags=(), translated_tags=(), title="a BLOCKED title"))
    assert policy.rejection_reason(artwork(tags=(), translated_tags=())) is None
    assert policy.rejection_reason(artwork(rating=Rating.UNKNOWN))


def test_pi_uses_matching_umo_and_custom_terms():
    from astrbot_plugin_pixiv_lookup_claydeck.main import PixivLookupPlugin

    plugin = PixivLookupPlugin(
        object(),
        {
            "session_policies": [
                {
                    "sessions": ["onebot:GroupMessage:123"],
                    "r18_enabled": True,
                    "custom_terms": ["猫"],
                }
            ]
        },
    )
    event = type("Event", (), {"unified_msg_origin": "onebot:GroupMessage:123"})()
    blocked = plugin._rejection_reason(artwork(tags=("猫",), translated_tags=()), event)
    assert blocked and "猫" in blocked


def test_recall_switch_can_skip_scheduling_without_changing_content_policy():
    policy = resolve_session_policy(
        {
            "session_policies": [
                {
                    "sessions": ["u"],
                    "r18_enabled": True,
                    "recall_enabled": False,
                }
            ]
        },
        "u",
    )
    assert policy.rejection_reason(artwork(rating=Rating.R18)) is None
    assert policy.recall_enabled is False


@pytest.mark.anyio
async def test_session_recall_override_controls_scheduling():
    from astrbot_plugin_pixiv_lookup_claydeck.main import PixivLookupPlugin

    class Recall:
        def __init__(self):
            self.calls = []

        def schedule(self, *args):
            self.calls.append(args)

    class Event:
        bot = object()

        unified_msg_origin = "onebot:GroupMessage:123"

        def get_self_id(self):
            return "42"

    plugin = PixivLookupPlugin(
        object(),
        {
            "global_settings": {"recall_enabled": True, "r18_recall_seconds": 30},
            "session_policies": [
                {"sessions": ["onebot:GroupMessage:123"], "recall_enabled": False}
            ],
        },
    )
    recall = Recall()
    plugin.recall_manager = recall

    await plugin._schedule_recalls(Event(), ("88",))

    assert recall.calls == []
