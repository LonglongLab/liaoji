"""Unified directory name matching (literal + Mandarin pinyin) for local & remote ends.

Single source of truth for conversation, contact, group-member, source-catalog,
and MCP directory filtering (PSU-2.290). Pure Python with stdlib-only
dependencies and zero database schema changes: SQLite callers register
deterministic UDFs via :func:`register_directory_match` while in-memory callers
invoke :func:`directory_match_rank` directly.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice

from chat_archive._pinyin_data import char_pinyin
from chat_archive.domain.tags import decode_tags_json
from chat_archive.search import normalize_search_text

#: Literal subsequence length cap (inherited from PSU-2.74).
MAX_FUZZY_QUERY_LENGTH = 16
#: Pinyin contiguous matching length cap (supports full pinyin for ~6-8 Hanzi names).
MAX_PINYIN_QUERY_LENGTH = 32

RANK_NONE = -1
RANK_LITERAL_PREFIX = 0
RANK_LITERAL_SUBSTRING = 1
RANK_PINYIN_PREFIX = 2
RANK_PINYIN_SUBSTRING = 3
RANK_FUZZY = 4

_DIGRAPH_INITIALS = frozenset({"zh", "ch", "sh"})

# Bounded caches sized to hold dense group-member working sets (e.g. 10k members x 4 fields = 40k+)
# without LRU thrashing on either negative or positive-hit paths while capping steady-state memory.
_MAX_CACHE_ENTRIES = 131_072
_EVICT_BATCH_SIZE = 16_384

_NORM_CACHE: dict[str, str] = {}
# Maps raw text -> (normalized_text, ascii_and_pinyin_letter_mask, has_hanzi, compact_primary_initials).
_PINYIN_META_CACHE: dict[str, tuple[str, int, bool, str]] = {}
# Maps normalized_text -> per-character pinyin reading tuples (for full DFS matches).
_READINGS_CACHE: dict[str, tuple[tuple[str, ...], ...]] = {}


def clear_directory_match_caches() -> None:
    """Reset internal matching caches (intended for tests & benchmarks)."""
    global _last_query_key, _last_compiled_query
    _last_query_key = None
    _last_compiled_query = None
    _NORM_CACHE.clear()
    _PINYIN_META_CACHE.clear()
    _READINGS_CACHE.clear()
    _compile_query_lru.cache_clear()
    _char_pinyin_info.cache_clear()


def directory_match_cache_size() -> int:
    """Return number of cached pinyin metadata entries (intended for tests & diagnostics)."""
    return len(_PINYIN_META_CACHE)


def directory_readings_cache_size() -> int:
    """Return number of cached reading-tuple entries (intended for tests & diagnostics)."""
    return len(_READINGS_CACHE)


def _evict_oldest[K, V](cache: dict[K, V]) -> None:
    for key in list(islice(cache, _EVICT_BATCH_SIZE)):
        cache.pop(key, None)


def _ascii_letter_mask(value: str) -> int:
    mask = 0
    for ch in value:
        code = ord(ch)
        if 97 <= code <= 122:
            mask |= 1 << (code - 97)
    return mask


@lru_cache(maxsize=8192)
def _char_pinyin_info(ch: str) -> tuple[int, str]:
    """Return ``(letter_mask, primary_initial)`` for ``ch`` (``(0, '')`` if non-Hanzi)."""
    py = char_pinyin(ch)
    if not py:
        return (0, "")
    mask = 0
    for syllable in py:
        for letter in syllable:
            lcode = ord(letter)
            if 97 <= lcode <= 122:
                mask |= 1 << (lcode - 97)
    return (mask, py[0][0])


def _normalize_cached(text: str) -> str:
    norm = _NORM_CACHE.get(text)
    if norm is not None:
        return norm
    norm = normalize_search_text(text)
    if len(_NORM_CACHE) >= _MAX_CACHE_ENTRIES:
        _evict_oldest(_NORM_CACHE)
    _NORM_CACHE[text] = norm
    return norm


def _get_pinyin_meta(text: str) -> tuple[str, int, bool, str]:
    meta = _PINYIN_META_CACHE.get(text)
    if meta is not None:
        return meta
    norm = _normalize_cached(text)
    mask = 0
    has_hanzi = False
    initials: list[str] = []
    for ch in norm:
        if ch.isspace():
            continue
        code = ord(ch)
        if 97 <= code <= 122:
            mask |= 1 << (code - 97)
            initials.append(ch)
            continue
        if code >= 0x3000:
            ch_mask, primary_initial = _char_pinyin_info(ch)
            if ch_mask:
                has_hanzi = True
                mask |= ch_mask
                initials.append(primary_initial)
                continue
        initials.append(ch)
    meta = (norm, mask, has_hanzi, "".join(initials) if has_hanzi else "")
    if len(_PINYIN_META_CACHE) >= _MAX_CACHE_ENTRIES:
        _evict_oldest(_PINYIN_META_CACHE)
    _PINYIN_META_CACHE[text] = meta
    return meta


def _get_readings(norm: str) -> tuple[tuple[str, ...], ...]:
    """Return cached per-character pinyin tuples, sized to hold dense positive-hit working sets."""
    readings = _READINGS_CACHE.get(norm)
    if readings is not None:
        return readings
    readings = tuple(char_pinyin(ch) if ord(ch) >= 0x3000 else () for ch in norm)
    if len(_READINGS_CACHE) >= _MAX_CACHE_ENTRIES:
        _evict_oldest(_READINGS_CACHE)
    _READINGS_CACHE[norm] = readings
    return readings


@dataclass(frozen=True)
class _CompiledQuery:
    raw_norm: str
    compact: str
    ascii_mask: int
    pinyin_enabled: bool
    subsequence_enabled: bool


_last_query_key: str | None = None
_last_compiled_query: _CompiledQuery | None = None


@lru_cache(maxsize=256)
def _compile_query_lru(query: str) -> _CompiledQuery:
    raw_norm = normalize_search_text(query).strip()
    compact = "".join(raw_norm.split())
    ascii_mask = _ascii_letter_mask(compact)
    return _CompiledQuery(
        raw_norm=raw_norm,
        compact=compact,
        ascii_mask=ascii_mask,
        pinyin_enabled=(ascii_mask != 0 and 0 < len(compact) <= MAX_PINYIN_QUERY_LENGTH),
        subsequence_enabled=(0 < len(raw_norm) <= MAX_FUZZY_QUERY_LENGTH),
    )


def _compile_query(query: str) -> _CompiledQuery:
    global _last_query_key, _last_compiled_query
    if query == _last_query_key and _last_compiled_query is not None:
        return _last_compiled_query
    compiled = _compile_query_lru(query)
    _last_query_key = query
    _last_compiled_query = compiled
    return compiled


def _is_subsequence(text: str, needle: str) -> bool:
    pos = 0
    for ch in needle:
        found = text.find(ch, pos)
        if found < 0:
            return False
        pos = found + 1
    return True


def _match_pinyin_norm(norm: str, compiled: _CompiledQuery) -> tuple[int, int] | None:
    readings = _READINGS_CACHE.get(norm)
    if readings is None:
        readings = _get_readings(norm)
    compact = compiled.compact
    n_len = len(norm)
    q_len = len(compact)
    memo: dict[tuple[int, int], int] = {}

    def dfs(ci: int, qi: int) -> int:
        if qi == q_len:
            return ci
        if ci >= n_len:
            return -1
        key = (ci, qi)
        cached = memo.get(key)
        if cached is not None:
            return cached

        ch = norm[ci]
        if ch.isspace():
            result = dfs(ci + 1, qi)
            memo[key] = result
            return result

        # 1. Exact literal character match (supports Hanzi+pinyin and English+pinyin hybrids).
        if ch == compact[qi]:
            hit = dfs(ci + 1, qi + 1)
            if hit >= 0:
                memo[key] = hit
                return hit

        py = readings[ci]
        if py:
            # 2. Complete syllable match.
            for syllable in py:
                if compact.startswith(syllable, qi):
                    hit = dfs(ci + 1, qi + len(syllable))
                    if hit >= 0:
                        memo[key] = hit
                        return hit

            # 3. Single initial match (prefer matching two initials e.g. 上海+sh over 1-char digraph).
            q_ch = compact[qi]
            for syllable in py:
                if syllable[0] == q_ch:
                    hit = dfs(ci + 1, qi + 1)
                    if hit >= 0:
                        memo[key] = hit
                        return hit
                    break

            # 4. Digraph initial match (zh / ch / sh).
            if qi + 1 < q_len:
                q_two = compact[qi : qi + 2]
                if q_two in _DIGRAPH_INITIALS:
                    for syllable in py:
                        if syllable.startswith(q_two):
                            hit = dfs(ci + 1, qi + 2)
                            if hit >= 0:
                                memo[key] = hit
                                return hit
                            break

            # 5. Final-token syllable prefix (keeps matching smoothly while typing a syllable).
            rem = compact[qi:]
            for syllable in py:
                if syllable.startswith(rem):
                    memo[key] = ci + 1
                    return ci + 1

        memo[key] = -1
        return -1

    for start in range(n_len):
        if norm[start].isspace():
            continue
        end = dfs(start, 0)
        if end > start:
            return (start, end)
    return None


def match_pinyin_span(text: str | None, query: str | None) -> tuple[int, int] | None:
    """Return the normalized ``(start, end)`` span if ``text`` matches ``query`` via pinyin."""
    if not text or not query:
        return None
    compiled = _compile_query(query)
    if not compiled.pinyin_enabled:
        return None
    norm, mask, has_hanzi, _initials = _get_pinyin_meta(text)
    if not has_hanzi or (mask & compiled.ascii_mask) != compiled.ascii_mask:
        return None
    return _match_pinyin_norm(norm, compiled)


def _rank_single(text: str | None, compiled: _CompiledQuery, *, allow_fuzzy: bool) -> int:
    if not text:
        return RANK_NONE
    needle = compiled.raw_norm
    if not compiled.pinyin_enabled:
        # Pure non-ASCII / overlong fast path: never decode or query the pinyin table.
        norm = _NORM_CACHE.get(text)
        if norm is None:
            norm = _normalize_cached(text)
        if norm.startswith(needle):
            return RANK_LITERAL_PREFIX
        if needle in norm:
            return RANK_LITERAL_SUBSTRING
        if allow_fuzzy and compiled.subsequence_enabled and _is_subsequence(norm, needle):
            return RANK_FUZZY
        return RANK_NONE

    meta = _PINYIN_META_CACHE.get(text)
    if meta is None:
        meta = _get_pinyin_meta(text)
    norm, mask, has_hanzi, initials = meta
    if (mask & compiled.ascii_mask) != compiled.ascii_mask:
        return RANK_NONE
    if norm.startswith(needle):
        return RANK_LITERAL_PREFIX
    if needle in norm:
        return RANK_LITERAL_SUBSTRING
    if has_hanzi:
        # Fast path: primary-initial prefix guarantees RANK_PINYIN_PREFIX without running DFS.
        if initials.startswith(compiled.compact):
            return RANK_PINYIN_PREFIX
        span = _match_pinyin_norm(norm, compiled)
        if span is not None:
            start, _end = span
            return RANK_PINYIN_PREFIX if norm[:start].strip() == "" else RANK_PINYIN_SUBSTRING
    if allow_fuzzy and compiled.subsequence_enabled and _is_subsequence(norm, needle):
        return RANK_FUZZY
    return RANK_NONE


def directory_match_rank(
    text: str | None,
    query: str | None,
    *,
    allow_fuzzy: bool = True,
) -> int:
    """Return match rank (``0..4``, lower is better) or ``-1`` when ``text`` does not match."""
    if not query:
        return RANK_LITERAL_PREFIX
    compiled = _compile_query(query)
    if not compiled.raw_norm:
        return RANK_NONE
    return _rank_single(text, compiled, allow_fuzzy=allow_fuzzy)


def directory_match_rank_many(
    texts: Iterable[str | None],
    query: str | None,
    *,
    allow_fuzzy: bool = True,
) -> int:
    """Return the best (lowest non-negative) match rank across ``texts``, or ``-1``."""
    if not query:
        return RANK_LITERAL_PREFIX
    compiled = _compile_query(query)
    if not compiled.raw_norm:
        return RANK_NONE
    best = RANK_NONE
    for text in texts:
        rank = _rank_single(text, compiled, allow_fuzzy=allow_fuzzy)
        if rank == RANK_LITERAL_PREFIX:
            return RANK_LITERAL_PREFIX
        if rank >= 0 and (best < 0 or rank < best):
            best = rank
    return best


def directory_member_match(texts: Iterable[str | None], query: str | None) -> bool:
    """Return whether any group-member name/alias/remark matches (literal substring or pinyin)."""
    return directory_match_rank_many(texts, query, allow_fuzzy=False) >= 0


def directory_tags_match_rank(tags_json: str | None, query: str | None) -> int:
    """Return best match rank (0..3, lower is better) across JSON-encoded tags, or -1."""
    if not tags_json or not query:
        return RANK_NONE
    tags = decode_tags_json(tags_json)
    if not tags:
        return RANK_NONE
    return directory_match_rank_many(tags, query, allow_fuzzy=False)


def first_matching_tag(tags: Iterable[str], query: str | None) -> str | None:
    """Return the best matching tag for ``query`` (literal prefix/substring or pinyin)."""
    if not query:
        return None
    best_tag: str | None = None
    best_rank = RANK_NONE
    compiled = _compile_query(query)
    if not compiled.raw_norm:
        return None
    for tag in tags:
        rank = _rank_single(tag, compiled, allow_fuzzy=False)
        if rank == RANK_LITERAL_PREFIX:
            return tag
        if rank >= 0 and (best_rank < 0 or rank < best_rank):
            best_rank = rank
            best_tag = tag
    return best_tag


def _udf_rank(*args: object) -> int:
    if len(args) < 2:
        return RANK_NONE
    query = args[-1]
    if not isinstance(query, str) or not query:
        return RANK_LITERAL_PREFIX
    compiled = _compile_query(query)
    if not compiled.raw_norm:
        return RANK_NONE
    best = RANK_NONE
    for value in args[:-1]:
        if not isinstance(value, str) or not value:
            continue
        rank = _rank_single(value, compiled, allow_fuzzy=True)
        if rank == RANK_LITERAL_PREFIX:
            return RANK_LITERAL_PREFIX
        if rank >= 0 and (best < 0 or rank < best):
            best = rank
    return best


def _udf_match(*args: object) -> int:
    return 1 if _udf_rank(*args) >= 0 else 0


def _udf_member_match(*args: object) -> int:
    n = len(args)
    if n < 2:
        return 0
    query = args[n - 1]
    if type(query) is not str or not query:
        return 1 if isinstance(query, str) and not query else 0
    compiled = _compile_query(query)
    needle = compiled.raw_norm
    if not needle:
        return 0
    if not compiled.pinyin_enabled:
        norm_get = _NORM_CACHE.get
        for idx in range(n - 1):
            value = args[idx]
            if type(value) is not str or not value:
                continue
            norm = norm_get(value)
            if norm is None:
                norm = _normalize_cached(value)
            if needle in norm:
                return 1
        return 0

    q_mask = compiled.ascii_mask
    compact = compiled.compact
    meta_get = _PINYIN_META_CACHE.get
    for idx in range(n - 1):
        value = args[idx]
        if type(value) is not str or not value:
            continue
        meta = meta_get(value)
        if meta is None:
            meta = _get_pinyin_meta(value)
        if (meta[1] & q_mask) != q_mask:
            continue
        norm = meta[0]
        if needle in norm:
            return 1
        if meta[2]:
            if compact in meta[3]:
                return 1
            if _match_pinyin_norm(norm, compiled) is not None:
                return 1
    return 0


def _udf_tags_rank(tags_json: object, query: object) -> int:
    if type(tags_json) is not str or not tags_json or type(query) is not str or not query:
        return RANK_NONE
    return directory_tags_match_rank(tags_json, query)


def _udf_tags_match(tags_json: object, query: object) -> int:
    return 1 if _udf_tags_rank(tags_json, query) >= 0 else 0


def _udf_tags_has_exact(tags_json: object, tag: object) -> int:
    if type(tags_json) is not str or not tags_json or type(tag) is not str or not tag:
        return 0
    return 1 if tag in decode_tags_json(tags_json) else 0


def register_directory_match(connection: sqlite3.Connection) -> None:
    """Register deterministic directory-matching SQLite UDFs on ``connection``."""
    connection.create_function("directory_match_rank", -1, _udf_rank, deterministic=True)
    connection.create_function("directory_match", -1, _udf_match, deterministic=True)
    connection.create_function("directory_member_match", -1, _udf_member_match, deterministic=True)
    connection.create_function("directory_tags_rank", 2, _udf_tags_rank, deterministic=True)
    connection.create_function("directory_tags_match", 2, _udf_tags_match, deterministic=True)
    connection.create_function("directory_tags_has_exact", 2, _udf_tags_has_exact, deterministic=True)
