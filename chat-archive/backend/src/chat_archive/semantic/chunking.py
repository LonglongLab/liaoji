"""Deterministic conversation chunking and session-bounded dirty-window re-chunking."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence

from chat_archive.ports.metadata import StoredRecord
from chat_archive.semantic.models import ChunkMessage, SemanticChunk
from chat_archive.semantic.snippet import is_greeting_or_filler

CHUNK_MAX_GAP_SECONDS = 900
CHUNK_MAX_CHARS = 320
CHUNK_MAX_MESSAGES = 12
CHUNK_OVERLAP_MESSAGES = 2
CHUNK_MIN_EFFECTIVE_CHARS = 15
CHUNK_MIN_SHORT_FACT_CHARS = 5

_SEGMENT_SPLIT_RE = re.compile(r"[\s。！？!?~.…、，,：:;；]+")
_QUESTION_END_RE = re.compile(r"[?？]\s*$")
_FACT_NUMBER_OR_TIME_RE = re.compile(
    r"(?:\d|[一二三四五六七八九十两半]+[点时分月日号楼层室栋排座]|"
    r"周[一二三四五六日天]|星期[一二三四五六日天]|"
    r"上午|下午|晚上|中午|凌晨)"
)
_FACT_PREDICATE_RE = re.compile(
    r"(?:位于|改到|定在|约在|寄到|送到|发到|转到|搬到|搬去|[在放留存挂贴藏塞摆是叫用])"
    r"[^\s。！？!?~.…、，,：:;；]{2,}"
)

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")
_WHITESPACE_RE = re.compile(r"\s+")
_BRACKET_ONLY_RE = re.compile(r"^(?:\[[^\[\]]{1,16}\]\s*)+$")

_EXACT_PLACEHOLDER_TOKENS = frozenset(
    {
        "[图片]",
        "[视频]",
        "[语音]",
        "[表情]",
        "[动画表情]",
        "[Sticker]",
        "[Emoji]",
        "[文件]",
        "[位置]",
        "[名片]",
        "[红包]",
        "[转账]",
        "[应用消息]",
        "[未知消息]",
        "[链接]",
        "[拍一拍]",
        "[撤回了一条消息]",
    }
)

_KNOWN_WECHAT_BRACKET_TOKEN_RE = re.compile(
    r"\[(?:"
    r"动画表情|表情|Sticker|Emoji|图片|视频|语音|位置|名片|转账|红包|文件|链接|应用消息|未知消息|未知|"
    r"微笑|撇嘴|色|发呆|得意|流泪|害羞|闭嘴|睡|大哭|尴尬|发怒|调皮|呲牙|惊讶|难过|囧|抓狂|吐|"
    r"偷笑|愉快|白眼|傲慢|困|惊恐|汗|憨笑|悠闲|奋斗|咒骂|疑问|嘘|晕|衰|骷髅|敲打|再见|擦汗|"
    r"抠鼻|鼓掌|坏笑|左哼哼|右哼哼|鄙视|委屈|快哭了|阴险|亲亲|可怜|菜刀|西瓜|啤酒|咖啡|猪头|"
    r"玫瑰|凋谢|嘴唇|爱心|心碎|蛋糕|炸弹|便便|月亮|太阳|拥抱|强|弱|握手|胜利|抱拳|勾引|拳头|"
    r"OK|NO|跳跳|发抖|怄火|转圈|嘿哈|捂脸|奸笑|机智|皱眉|耶|吃瓜|加油|天啊|Emm|社会社会|"
    r"旺柴|好的|哇|破涕为笑|裂开|苦涩|叹气|让我看看|666|烟花|福|合十|庆祝|笑脸|生病|脸红|恐惧|"
    r"失望|无语|鬼魂|合掌|强壮|礼物|派对|爆竹|蜡烛|发财"
    r")\]"
)


def normalize_account_id(source_account_id: str | None) -> str:
    """Normalize unattributed account IDs to empty string, matching SQLite state."""
    return source_account_id or ""


def _clean_raw_text(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    return cleaned.strip()


def _has_meaningful_alnum(text: str) -> bool:
    for ch in text:
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("L", "N"):
            return True
    return False


def is_noise_or_emoji_only(text: str, *, message_type: str | None = None) -> bool:
    """Return True if text is empty, a media/emoji placeholder, or lacks meaningful chars."""
    cleaned = _clean_raw_text(text)
    if not cleaned:
        return True
    if cleaned in _EXACT_PLACEHOLDER_TOKENS:
        return True
    if message_type == "emoji" and _BRACKET_ONLY_RE.match(cleaned) is not None:
        return True
    without_known_tokens = _KNOWN_WECHAT_BRACKET_TOKEN_RE.sub("", cleaned).strip()
    if not without_known_tokens:
        return True
    return not _has_meaningful_alnum(without_known_tokens)


def extract_message_text(record: StoredRecord) -> str | None:
    """Extract searchable message/transcript text, or None if ineligible."""
    if record.message_type not in (None, "text", "audio"):
        return None
    if record.message_type == "audio" or (record.message_type is None and record.transcript is not None):
        combined = _clean_raw_text(record.transcript.text) if record.transcript is not None else ""
    elif record.message_type is None and (record.attachment_refs or record.app_card_json):
        return None
    else:
        combined = _clean_raw_text(record.content_text or "")

    if not combined or is_noise_or_emoji_only(combined, message_type=record.message_type):
        return None
    return combined


def effective_char_count(text: str) -> int:
    """Count non-whitespace characters for minimum-chunk-size filtering."""
    return len(_WHITESPACE_RE.sub("", text))


def is_short_factual_standalone(text: str) -> bool:
    """Return True for concise standalone declarative facts (location/time/code/value).

    Rejects greetings, acknowledgments, emoji/placeholders, questions, and low-entropy
    filler while preserving short high-signal facts such as a placement or schedule note.
    """
    cleaned = _clean_raw_text(text)
    if not cleaned or is_noise_or_emoji_only(cleaned):
        return False
    without_tokens = _KNOWN_WECHAT_BRACKET_TOKEN_RE.sub("", cleaned).strip()
    if not without_tokens or _QUESTION_END_RE.search(without_tokens) is not None:
        return False
    if is_greeting_or_filler(without_tokens):
        return False
    segments = [seg for seg in _SEGMENT_SPLIT_RE.split(without_tokens) if seg]
    if not segments or all(is_greeting_or_filler(seg) for seg in segments):
        return False
    meaningful = [
        ch for ch in without_tokens if unicodedata.category(ch).startswith(("L", "N"))
    ]
    if len(meaningful) < CHUNK_MIN_SHORT_FACT_CHARS or len(set(meaningful)) < 4:
        return False
    return (
        _FACT_NUMBER_OR_TIME_RE.search(without_tokens) is not None
        or _FACT_PREDICATE_RE.search(without_tokens) is not None
    )


def _record_order_key(record: StoredRecord) -> tuple[int, int, int, str]:
    return (
        record.created_at,
        record.source_sequence,
        record.source_local_id,
        record.record_key,
    )


def _message_order_key(msg: ChunkMessage) -> tuple[int, int, int, str]:
    return (
        msg.created_at,
        msg.source_sequence,
        msg.source_local_id,
        msg.record_key,
    )


def _compute_chunk_id(
    *,
    archive_id: str,
    source_account_id: str,
    conversation_id: str,
    start_record_key: str,
    end_record_key: str,
    text: str,
    slice_index: int | None = None,
) -> str:
    text_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    parts = [
        archive_id,
        source_account_id,
        conversation_id,
        start_record_key,
        end_record_key,
        text_sha256,
    ]
    if slice_index is not None:
        parts.append(f"slice:{slice_index}")
    payload = "\x00".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _split_oversized_text(text: str, *, max_chars: int, min_effective_chars: int) -> list[str]:
    """Split a single message exceeding `max_chars` into overlapping <=max_chars slices."""
    if len(text) <= max_chars:
        return [text]
    overlap = min(40, max(0, max_chars // 8))
    step = max(1, max_chars - overlap)
    slices: list[str] = []
    start = 0
    total_len = len(text)
    while start < total_len:
        end = min(total_len, start + max_chars)
        piece = text[start:end].strip()
        if effective_char_count(piece) >= min_effective_chars:
            slices.append(piece)
        if end >= total_len:
            break
        next_start = start + step
        if total_len - next_start < min_effective_chars and total_len > max_chars:
            tail_start = max(start + 1, total_len - max_chars)
            tail_piece = text[tail_start:total_len].strip()
            if tail_piece and (not slices or tail_piece != slices[-1]):
                if effective_char_count(tail_piece) >= min_effective_chars:
                    slices.append(tail_piece)
            break
        start = next_start
    return slices


def _make_chunk(
    *,
    archive_id: str,
    source_account_id: str,
    conversation_id: str,
    window: Sequence[ChunkMessage],
    text: str,
    min_effective_chars: int = CHUNK_MIN_EFFECTIVE_CHARS,
) -> SemanticChunk | None:
    eff_chars = effective_char_count(text)
    if eff_chars < min_effective_chars and not is_short_factual_standalone(text):
        return None
    first = window[0]
    last = window[-1]
    chunk_id = _compute_chunk_id(
        archive_id=archive_id,
        source_account_id=source_account_id,
        conversation_id=conversation_id,
        start_record_key=first.record_key,
        end_record_key=last.record_key,
        text=text,
    )
    return SemanticChunk(
        chunk_id=chunk_id,
        archive_id=archive_id,
        source_account_id=source_account_id,
        conversation_id=conversation_id,
        start_created_at=first.created_at,
        end_created_at=last.created_at,
        start_record_key=first.record_key,
        end_record_key=last.record_key,
        anchor_record_key=first.record_key,
        message_count=len(window),
        char_count=len(text),
        effective_char_count=eff_chars,
        text=text,
        message_keys=tuple(m.record_key for m in window),
        messages=tuple(window),
    )


def chunk_conversation_messages(
    *,
    archive_id: str,
    source_account_id: str | None,
    conversation_id: str,
    messages: Sequence[ChunkMessage],
    max_gap_seconds: int = CHUNK_MAX_GAP_SECONDS,
    max_chars: int = CHUNK_MAX_CHARS,
    max_messages: int = CHUNK_MAX_MESSAGES,
    overlap_messages: int = CHUNK_OVERLAP_MESSAGES,
    min_effective_chars: int = CHUNK_MIN_EFFECTIVE_CHARS,
) -> list[SemanticChunk]:
    """Deterministically chunk pre-filtered messages within one conversation scope."""
    if max_gap_seconds < 0:
        raise ValueError("max_gap_seconds must be non-negative")
    if max_chars <= 0 or max_messages <= 0:
        raise ValueError("max_chars and max_messages must be positive")
    if overlap_messages < 0:
        raise ValueError("overlap_messages must be non-negative")

    norm_account = normalize_account_id(source_account_id)
    deduped: dict[str, ChunkMessage] = {}
    for msg in messages:
        deduped[msg.record_key] = msg
    ordered = sorted(deduped.values(), key=_message_order_key)
    if not ordered:
        return []

    sessions: list[list[ChunkMessage]] = []
    current_session: list[ChunkMessage] = [ordered[0]]
    for msg in ordered[1:]:
        if msg.created_at - current_session[-1].created_at > max_gap_seconds:
            sessions.append(current_session)
            current_session = [msg]
        else:
            current_session.append(msg)
    sessions.append(current_session)

    chunks: list[SemanticChunk] = []
    for session in sessions:
        start = 0
        total = len(session)
        while start < total:
            if len(session[start].text) > max_chars:
                single = session[start]
                for slice_index, piece in enumerate(
                    _split_oversized_text(
                        single.text,
                        max_chars=max_chars,
                        min_effective_chars=min_effective_chars,
                    )
                ):
                    eff = effective_char_count(piece)
                    if eff >= min_effective_chars:
                        chunk_id = _compute_chunk_id(
                            archive_id=archive_id,
                            source_account_id=norm_account,
                            conversation_id=conversation_id,
                            start_record_key=single.record_key,
                            end_record_key=single.record_key,
                            text=piece,
                            slice_index=slice_index,
                        )
                        chunks.append(
                            SemanticChunk(
                                chunk_id=chunk_id,
                                archive_id=archive_id,
                                source_account_id=norm_account,
                                conversation_id=conversation_id,
                                start_created_at=single.created_at,
                                end_created_at=single.created_at,
                                start_record_key=single.record_key,
                                end_record_key=single.record_key,
                                anchor_record_key=single.record_key,
                                message_count=1,
                                char_count=len(piece),
                                effective_char_count=eff,
                                text=piece,
                                message_keys=(single.record_key,),
                                messages=(single,),
                            )
                        )
                start += 1
                continue

            end = start
            running_chars = 0
            while end < total and (end - start) < max_messages:
                msg_text = session[end].text
                projected = running_chars + (1 if end > start else 0) + len(msg_text)
                if projected > max_chars:
                    break
                running_chars = projected
                end += 1

            if end == start:
                end = start + 1

            window = session[start:end]
            joined = "\n".join(m.text for m in window)
            if (
                effective_char_count(joined) >= min_effective_chars
                or is_short_factual_standalone(joined)
            ):
                chunk = _make_chunk(
                    archive_id=archive_id,
                    source_account_id=norm_account,
                    conversation_id=conversation_id,
                    window=window,
                    text=joined,
                    min_effective_chars=min_effective_chars,
                )
                if chunk is not None:
                    chunks.append(chunk)

            if end >= total:
                break
            start = max(start + 1, end - overlap_messages)

    return chunks


def chunk_records(
    *,
    archive_id: str,
    records: Iterable[StoredRecord],
    max_gap_seconds: int = CHUNK_MAX_GAP_SECONDS,
    max_chars: int = CHUNK_MAX_CHARS,
    max_messages: int = CHUNK_MAX_MESSAGES,
    overlap_messages: int = CHUNK_OVERLAP_MESSAGES,
    min_effective_chars: int = CHUNK_MIN_EFFECTIVE_CHARS,
) -> list[SemanticChunk]:
    """Group StoredRecords by `(archive_id, source_account_id, conversation_id)` and chunk."""
    grouped: dict[tuple[str, str], dict[str, StoredRecord]] = {}
    for record in records:
        scope = (normalize_account_id(record.source_account_id), record.conversation_id)
        bucket = grouped.setdefault(scope, {})
        bucket[record.record_key] = record

    all_chunks: list[SemanticChunk] = []
    for (norm_account, conversation_id) in sorted(grouped):
        scoped_records = sorted(grouped[(norm_account, conversation_id)].values(), key=_record_order_key)
        chunk_msgs: list[ChunkMessage] = []
        for record in scoped_records:
            extracted = extract_message_text(record)
            if extracted is None:
                continue
            chunk_msgs.append(
                ChunkMessage(
                    record_key=record.record_key,
                    created_at=record.created_at,
                    source_sequence=record.source_sequence,
                    source_local_id=record.source_local_id,
                    text=extracted,
                    sender_uid=record.sender_uid,
                    sender_display_name=record.sender_display_name,
                    is_self=bool(record.is_self),
                    message_type=record.message_type,
                )
            )
        all_chunks.extend(
            chunk_conversation_messages(
                archive_id=archive_id,
                source_account_id=norm_account,
                conversation_id=conversation_id,
                messages=chunk_msgs,
                max_gap_seconds=max_gap_seconds,
                max_chars=max_chars,
                max_messages=max_messages,
                overlap_messages=overlap_messages,
                min_effective_chars=min_effective_chars,
            )
        )
    return all_chunks


def find_affected_session_bounds(
    ordered_timestamps: Sequence[int],
    dirty_ranges: Sequence[tuple[int, int]],
    *,
    max_gap_seconds: int = CHUNK_MAX_GAP_SECONDS,
) -> list[tuple[int, int]]:
    """Return coalesced `[session_start_ts, session_end_ts]` bounds covering dirty ranges.

    Because `max_gap_seconds` is a hard split boundary with zero cross-session overlap,
    only sessions touching or within `max_gap_seconds` of a dirty range need re-chunking.
    """
    if not dirty_ranges:
        return []

    normalized_dirty = [(min(a, b), max(a, b)) for a, b in dirty_ranges]
    if not ordered_timestamps:
        return sorted(normalized_dirty)

    sorted_ts = sorted(ordered_timestamps)
    sessions: list[tuple[int, int]] = []
    s_start = sorted_ts[0]
    s_end = sorted_ts[0]
    for ts in sorted_ts[1:]:
        if ts - s_end > max_gap_seconds:
            sessions.append((s_start, s_end))
            s_start = ts
            s_end = ts
        else:
            s_end = ts
    sessions.append((s_start, s_end))

    affected: list[tuple[int, int]] = []
    for sess_start, sess_end in sessions:
        for d_min, d_max in normalized_dirty:
            if sess_end >= d_min - max_gap_seconds and sess_start <= d_max + max_gap_seconds:
                affected.append((sess_start, sess_end))
                break

    for d_min, d_max in normalized_dirty:
        if not any(a <= d_max and b >= d_min for a, b in affected):
            affected.append((d_min, d_max))

    affected.sort()
    merged: list[tuple[int, int]] = []
    for start, end in affected:
        if not merged or start > merged[-1][1] + max_gap_seconds:
            merged.append((start, end))
        else:
            prev_start, prev_end = merged[-1]
            merged[-1] = (min(prev_start, start), max(prev_end, end))
    return merged


def rechunk_dirty_windows(
    *,
    archive_id: str,
    source_account_id: str | None,
    conversation_id: str,
    records: Sequence[StoredRecord],
    dirty_ranges: Sequence[tuple[int, int]],
    max_gap_seconds: int = CHUNK_MAX_GAP_SECONDS,
    max_chars: int = CHUNK_MAX_CHARS,
    max_messages: int = CHUNK_MAX_MESSAGES,
    overlap_messages: int = CHUNK_OVERLAP_MESSAGES,
    min_effective_chars: int = CHUNK_MIN_EFFECTIVE_CHARS,
) -> tuple[list[tuple[int, int]], list[SemanticChunk]]:
    """Re-chunk only the `>900s`-bounded sessions affected by `dirty_ranges`."""
    norm_account = normalize_account_id(source_account_id)
    scoped = [
        r
        for r in records
        if normalize_account_id(r.source_account_id) == norm_account
        and r.conversation_id == conversation_id
    ]
    scoped_timestamps = [r.created_at for r in scoped]
    bounds = find_affected_session_bounds(
        scoped_timestamps,
        dirty_ranges,
        max_gap_seconds=max_gap_seconds,
    )
    if not bounds:
        return [], []

    recomputed: list[SemanticChunk] = []
    for win_start, win_end in bounds:
        window_records = [
            r for r in scoped if win_start <= r.created_at <= win_end
        ]
        recomputed.extend(
            chunk_records(
                archive_id=archive_id,
                records=window_records,
                max_gap_seconds=max_gap_seconds,
                max_chars=max_chars,
                max_messages=max_messages,
                overlap_messages=overlap_messages,
                min_effective_chars=min_effective_chars,
            )
        )
    return bounds, recomputed


__all__ = [
    "CHUNK_MAX_CHARS",
    "CHUNK_MAX_GAP_SECONDS",
    "CHUNK_MAX_MESSAGES",
    "CHUNK_MIN_EFFECTIVE_CHARS",
    "CHUNK_OVERLAP_MESSAGES",
    "chunk_conversation_messages",
    "chunk_records",
    "effective_char_count",
    "extract_message_text",
    "find_affected_session_bounds",
    "is_noise_or_emoji_only",
    "normalize_account_id",
    "rechunk_dirty_windows",
]
