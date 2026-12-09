"""Online Pixiv Chinese/English tag dictionary with a durable local cache."""
from __future__ import annotations
import asyncio
import os
import sqlite3
import tempfile
import time
import unicodedata
from pathlib import Path
import aiohttp
from .tag_search import BuiltinTagAliasProvider

DICTIONARY_URL = "https://raw.githubusercontent.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table/main/tag.sqlite"
UPDATE_INTERVAL_SECONDS = 24 * 60 * 60
MAX_DATABASE_BYTES = 32 * 1024 * 1024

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
        self.source = "内置词典"
        self._load_cache()

    @property
    def aliases(self) -> dict[str, tuple[tuple[str, str], ...]]:
        return self._aliases

    def translate(self, tag: str) -> str:
        candidates = self._aliases.get(_normalize(tag))
        if candidates:
            if len(candidates) > 1:
                raise AmbiguousTagAliasError(tag, candidates)
            return candidates[0][0]
        return self.fallback.translate(tag)

    def _load_cache(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            aliases = _read_sqlite_dictionary(self.cache_path)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.load_error = exc
            return
        self._aliases = aliases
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
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(DICTIONARY_URL) as response:
                    response.raise_for_status()
                    total = 0
                    with temp_path.open("wb") as handle:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            total += len(chunk)
                            if total > MAX_DATABASE_BYTES:
                                raise ValueError("在线标签词典超过大小限制")
                            handle.write(chunk)
            aliases = await asyncio.to_thread(_read_sqlite_dictionary, temp_path)
            os.replace(temp_path, self.cache_path)
            self._aliases = aliases
            self.source = "在线词典"
            self.load_error = None
            return True
        finally:
            temp_path.unlink(missing_ok=True)

def _read_sqlite_dictionary(path: Path) -> dict[str, tuple[tuple[str, str], ...]]:
    """Find source table by columns, validate it, and build alias choices."""
    aliases: dict[str, dict[str, str]] = {}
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
            if not {"name", "cn_name", "en_name"}.issubset(columns):
                continue
            query = f'SELECT "name", "cn_name", "en_name" FROM "{escaped}" WHERE "name" IS NOT NULL'
            for name, chinese, english in connection.execute(query):
                name, chinese, english = (
                    str(value or "").strip() for value in (name, chinese, english)
                )
                if not name:
                    continue
                for alias in {chinese, english} - {""}:
                    aliases.setdefault(_normalize(alias), {})[name] = english
            break
    finally:
        connection.close()
    if not aliases:
        raise ValueError("SQLite 词典中没有找到 name/cn_name/en_name 数据表")
    return {
        alias: tuple(sorted(names.items(), key=lambda item: item[0].casefold()))
        for alias, names in aliases.items()
    }
