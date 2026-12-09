"""按完整 UMO 解析 Pixiv 内容与撤回策略。"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

from .models import Artwork, Rating


def _normalize(value: object) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _terms(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def _bounded_int(value: object, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    r18_enabled: bool = False
    r18g_enabled: bool = False
    recall_enabled: bool = True
    recall_seconds: int = 120
    terms: tuple[str, ...] = ()
    match_mode: str = "宽松"

    def rejection_reason(self, artwork: Artwork) -> str | None:
        if artwork.rating is Rating.UNKNOWN:
            return "无法可靠确认该作品的内容分级，为安全起见未发送图片。"
        if artwork.rating is Rating.R18 and not self.r18_enabled:
            return "该作品分级为 R-18，R18 开关未开启（当前会话策略），不能发送。"
        if artwork.rating is Rating.R18G and not self.r18g_enabled:
            return "该作品分级为 R-18G，R18G 开关未开启（当前会话策略），不能发送。"
        if term := self.matched_term(artwork):
            return f"作品命中屏蔽词“{term}”，不能发送。"
        return None

    def matched_term(self, artwork: Artwork) -> str:
        normalized_terms = {_normalize(term): term for term in self.terms}
        texts = [*artwork.tags, *artwork.translated_tags]
        if self.match_mode == "严格":
            texts.append(artwork.title)
        for text in texts:
            normalized = _normalize(text)
            for term, original in normalized_terms.items():
                matched = term in normalized if self.match_mode == "严格" else term == normalized
                if term and matched:
                    return original
        return ""


def resolve_session_policy(config: Mapping, umo: str) -> SessionPolicy:
    """组合全局默认、全局屏蔽词和匹配 UMO 的分组策略。"""
    global_settings = config.get("global_settings", {})
    if not isinstance(global_settings, Mapping):
        global_settings = {}

    def global_value(key: str, default):
        return global_settings.get(key, config.get(key, default))

    raw_groups = config.get("session_policies", [])
    groups = raw_groups if isinstance(raw_groups, (list, tuple)) else []
    matched: Mapping = {}
    normalized_umo = str(umo or "").strip()
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        sessions = group.get("sessions", [])
        if isinstance(sessions, (list, tuple)) and normalized_umo in sessions:
            matched = group
            break
    mode = global_value("keyword_match_mode", "宽松")
    if mode not in {"宽松", "严格"}:
        mode = "宽松"
    return SessionPolicy(
        r18_enabled=bool(
            matched.get("r18_enabled", global_value("r18_enabled", False)),
        ),
        r18g_enabled=bool(
            matched.get("r18g_enabled", global_value("r18g_enabled", False)),
        ),
        recall_enabled=bool(
            matched.get("recall_enabled", global_value("recall_enabled", True)),
        ),
        recall_seconds=_bounded_int(
            matched.get("recall_seconds", global_value("r18_recall_seconds", 120)),
            120,
            5,
            120,
        ),
        terms=(
            *_terms(global_value("global_safety_terms", [])),
            *_terms(matched.get("custom_terms", [])),
        ),
        match_mode=mode,
    )
