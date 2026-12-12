"""Shared pure-domain helpers for WeChat native tags (PSU-2.325).

Zero imports from ``chat_archive.local`` or any decryption/platform adapter so
both local and self-hosted remote server code share identical normalization,
JSON encoding, and matched-member-tag value types.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import cast

MAX_TAGS_PER_ENTITY = 64
MAX_TAG_LENGTH = 128


@dataclass(frozen=True)
class MatchedMemberTag:
    """Indicates a group conversation matched via one of its tagged members."""

    member_name: str
    tag: str


def empty_tag_counts() -> dict[str, int]:
    """Typed default_factory for frozen dataclasses carrying ``tag_counts``."""
    return {}


def normalize_tags(raw: Iterable[object] | None) -> tuple[str, ...]:
    """Strip, drop blanks, preserve first-seen order, deduplicate, and bound."""
    if raw is None:
        return ()
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_TAG_LENGTH:
            cleaned = cleaned[:MAX_TAG_LENGTH].strip()
            if not cleaned:
                continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= MAX_TAGS_PER_ENTITY:
            break
    return tuple(result)


def encode_tags_json(tags: Iterable[str] | None) -> str | None:
    """Encode normalized tags as compact JSON array, or ``None`` when empty."""
    normalized = normalize_tags(tags)
    if not normalized:
        return None
    return json.dumps(list(normalized), ensure_ascii=False, separators=(",", ":"))


def decode_tags_json(raw: object) -> tuple[str, ...]:
    """Decode stored JSON tag array defensively into a normalized tuple."""
    if not isinstance(raw, str) or not raw.strip():
        return ()
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return ()
    if not isinstance(parsed, list):
        return ()
    return normalize_tags(cast(list[object], parsed))


def sort_tag_counts(counts: dict[str, int]) -> dict[str, int]:
    """Return tag counts sorted deterministically: highest count first, then tag name."""
    return {
        tag: count
        for tag, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
        if count > 0
    }
