"""Online Pixiv Chinese/English tag dictionary with a durable local cache."""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import aiohttp

from .tag_search import BuiltinTagAliasProvider

DICTIONARY_URL = "https://raw.githubusercontent.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table/main/tag.sqlite"
UPDATE_INTERVAL_SECONDS = 24 * 60 * 60
MAX_DATABASE_BYTES = 32 * 1024 * 1024
FUZZY_MATCH_THRESHOLD = 0.72
ALIAS_QUALIFIER = re.compile(r"\s*\([^()]+\)$")

def _normalize(value: object) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()

class AmbiguousTagAliasError(ValueError):
    """Raised when a translated name maps to several actual Pixiv tags."""
    def __init__(self, alias: str, candidates: tuple[tuple[str, str], ...]) -> None:
        shown = candidates[:10]
        choices = "\n".join(
            f"{index}. {name}" + (f"（{english}）" if english else "")
            for index, (name, english) in enumerate(shown, 1)
        )
        remaining = len(candidates) - len(shown)
        more = f"\n其余还有 {remaining} 个候选。" if remaining else ""
        super().__init__(
            f"译名“{alias}”对应多个 Pixiv 标签，请从下列候选中选择，"
            f"并用完整标签重新查询：\n{choices}{more}"
        )

class OnlineTagAliasProvider:
    """Loads the upstream SQLite table, falling back to the bundled TSV."""
    def __init__(self, cache_path: Path, fallback_path: Path | None = None) -> None:
        self.cache_path = Path(cache_path)
        self.fallback = BuiltinTagAliasProvider(fallback_path)
        self.load_error: Exception | None = self.fallback.load_error
        self._aliases: dict[str, tuple[tuple[str, str], ...]] = {}
        self._entries: tuple[tuple[str, str, str, int], ...] = ()
        self.source = "内置词典"
        self._load_cache()

    @property
    def aliases(self) -> dict[str, tuple[tuple[str, str], ...]]:
        return self._aliases

    def translate(self, tag: str) -> str:
        normalized = _normalize(tag)
        # 原始 Pixiv 标签精确优先，避免 R-18 被自身译名候选拦截。
        for name, _, _, _ in self._entries:
            if _normalize(name) == normalized:
                return name

        candidates = self._find_fuzzy_candidates(normalized)
        if candidates:
            first = candidates[0]
            # 多个译名命中时，优先采用作品数显著更高的 Pixiv 标签。
            if len(candidates) > 1 and (
                first[3] <= 0 or first[3] < candidates[1][3] * 3
            ):
                raise AmbiguousTagAliasError(
                    tag, tuple((item[0], item[2]) for item in candidates)
                )
            return first[0]
        return self.fallback.translate(tag)

    def _find_fuzzy_candidates(self, query: str) -> list[tuple[str, str, str, int, float]]:
        matches: dict[str, tuple[str, str, str, int, float]] = {}
        for name, chinese, english, posts in self._entries:
            score = max(
                (_fuzzy_match_score(query, _normalize(alias)) for alias in (chinese, english)),
                default=0.0,
            )
            if score < FUZZY_MATCH_THRESHOLD:
                continue
            current = matches.get(name)
            if current is None or score > current[4]:
                matches[name] = (name, chinese, english, posts, score)
        if not matches:
            return []
        best_score = max(item[4] for item in matches.values())
        return sorted(
            (item for item in matches.values() if item[4] == best_score),
            key=lambda item: (-item[3], item[0].casefold()),
        )

    def _load_cache(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            entries = _read_sqlite_dictionary(self.cache_path)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.load_error = exc
            return
        self._set_entries(entries)
        self.source = "在线词典缓存"
        self.load_error = None

    def update_due(self, now: float | None = None) -> bool:
        if not self.cache_path.is_file():
            return True
        if self.load_error is not None:
            return True
        age = (time.time() if now is None else now) - self.cache_path.stat().st_mtime
        return age >= UPDATE_INTERVAL_SECONDS

    async def refresh_if_due(self) -> bool:
        if not self.update_due():
            return False
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix="tag-dictionary-", suffix=".sqlite", dir=self.cache_path.parent
        )
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.get(DICTIONARY_URL) as response,
            ):
                response.raise_for_status()
                total = 0
                with temp_path.open("wb") as handle:
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        total += len(chunk)
                        if total > MAX_DATABASE_BYTES:
                            raise ValueError("在线标签词典超过大小限制")
                        handle.write(chunk)
            entries = await asyncio.to_thread(_read_sqlite_dictionary, temp_path)
            os.replace(temp_path, self.cache_path)
            self._set_entries(entries)
            self.source = "在线词典"
            self.load_error = None
            return True
        finally:
            temp_path.unlink(missing_ok=True)

    def _set_entries(self, entries: tuple[tuple[str, str, str, int], ...]) -> None:
        self._entries = entries
        aliases: dict[str, dict[str, str]] = {}
        for name, chinese, english, _ in entries:
            for alias in {chinese, english} - {""}:
                aliases.setdefault(_normalize(alias), {})[name] = english
        self._aliases = {
            alias: tuple(sorted(names.items(), key=lambda item: item[0].casefold()))
            for alias, names in aliases.items()
        }


def _fuzzy_match_score(query: str, alias: str) -> float:
    if not query or not alias:
        return 0.0
    # 词典会用括号补充作品名等说明，例如“妄想天使（绝区零）”。
    if query == alias or (alias.endswith(")") and query == ALIAS_QUALIFIER.sub("", alias)):
        return 1.0
    if alias in query:
        # 通用短标签不能吞掉查询中的限定词。
        return 0.0
    if query in alias:
        return 0.92 + 0.08 * len(query) / len(alias)
    if min(len(query), len(alias)) < 3:
        return 0.0
    return SequenceMatcher(None, query, alias).ratio()


def _read_sqlite_dictionary(path: Path) -> tuple[tuple[str, str, str, int], ...]:
    """读取在线词典标签、译名及作品数。"""
    entries: list[tuple[str, str, str, int]] = []
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise ValueError("SQLite 词典校验失败")
        tables = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (table_name,) in tables:
            escaped = str(table_name).replace('"', '""')
            columns = {
                row[1]
                for row in connection.execute(f'PRAGMA table_info("{escaped}")')
            }
            if not {"name", "cn_name", "en_name", "posts"}.issubset(columns):
                continue
            query = (
                f'SELECT "name", "cn_name", "en_name", "posts" '
                f'FROM "{escaped}" WHERE "name" IS NOT NULL'
            )
            for name, chinese, english, posts in connection.execute(query):
                name, chinese, english = (
                    str(value or "").strip() for value in (name, chinese, english)
                )
                if not name:
                    continue
                try:
                    posts = max(0, int(posts or 0))
                except (TypeError, ValueError):
                    posts = 0
                entries.append((name, chinese, english, posts))
            break
    finally:
        connection.close()
    if not entries:
        raise ValueError("SQLite 词典中没有找到 name/cn_name/en_name 数据表")
    return tuple(entries)
