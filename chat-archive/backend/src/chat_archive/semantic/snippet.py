"""Zero-model-cost snippet selection and accidental substring underline offsets."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from chat_archive.search import normalize_search_text
from chat_archive.semantic.models import (
    ChunkMessage,
    SnippetLine,
    SnippetSelection,
    SnippetSpan,
)

DEFAULT_SNIPPET_MAX_CHARS = 160
_TRAILING_PUNCT_RE = re.compile(r"[\s。！？!?~.…、，,：:;；]+")
_REPEATED_REACTION_RE = re.compile(r"^[嗯哦哈呵嘻啊呀哇唉嘿哼]+$")

_FILLER_PHRASES = frozenset(
    {
        "嗯",
        "嗯嗯",
        "哦",
        "哦哦",
        "好",
        "好的",
        "好滴",
        "好哒",
        "行",
        "行吧",
        "收到",
        "明白",
        "了解",
        "哈哈",
        "哈哈哈",
        "呵呵",
        "嘿嘿",
        "嘻嘻",
        "谢谢",
        "多谢",
        "感谢",
        "ok",
        "okay",
        "yes",
        "no",
        "hi",
        "hello",
        "hey",
        "在吗",
        "在",
        "早",
        "早安",
        "晚安",
        "拜拜",
        "88",
        "666",
        "1",
        "+1",
    }
)


def is_greeting_or_filler(text: str) -> bool:
    """Return True if a short message is pure greeting, acknowledgment, or filler."""
    stripped = _TRAILING_PUNCT_RE.sub("", normalize_search_text(text))
    if not stripped:
        return True
    if stripped in _FILLER_PHRASES:
        return True
    if _REPEATED_REACTION_RE.match(stripped) is not None:
        return True
    return not any(
        unicodedata.category(ch).startswith(("L", "N"))
        for ch in stripped
    )


def _normalized_with_origin_map(text: str) -> tuple[str, list[int]]:
    norm_chars: list[str] = []
    origin_indices: list[int] = []
    for orig_idx, ch in enumerate(text):
        piece = unicodedata.normalize("NFKC", ch).casefold()
        for norm_ch in piece:
            norm_chars.append(norm_ch)
            origin_indices.append(orig_idx)
    return "".join(norm_chars), origin_indices


_MAX_TOKEN_SUBSTRING_SCAN_CHARS = 128


def _query_terms(query_norm: str) -> list[str]:
    terms: set[str] = set()
    for token in query_norm.split():
        if len(token) >= 2:
            terms.add(token)
            prefix = token[:_MAX_TOKEN_SUBSTRING_SCAN_CHARS]
            max_w = min(len(prefix), 12)
            for width in range(max_w, 1, -1):
                for idx in range(len(prefix) - width + 1):
                    terms.add(prefix[idx : idx + width])
    return sorted(terms, key=len, reverse=True)


def find_accidental_match_spans(preview_text: str, query: str) -> tuple[SnippetSpan, ...]:
    """Find `>= 2`-char accidental query substring spans for subtle underline only.

    Never emits 1-character matches and is strictly for subtle underline cues —
    semantic hits must never fabricate word-level bold highlights.
    """
    if not preview_text or not query:
        return ()
    if len(query.strip()) < 2:
        return ()
    query_norm = normalize_search_text(query).strip()
    if len(query_norm) < 2:
        return ()

    preview_norm, origin_map = _normalized_with_origin_map(preview_text)
    if len(preview_norm) < 2:
        return ()

    raw_intervals: list[tuple[int, int]] = []
    for term in _query_terms(query_norm):
        search_from = 0
        while True:
            pos = preview_norm.find(term, search_from)
            if pos < 0:
                break
            end_pos = pos + len(term)
            orig_start = origin_map[pos]
            orig_end = origin_map[end_pos - 1] + 1
            if orig_end - orig_start >= 2:
                raw_intervals.append((orig_start, orig_end))
            search_from = pos + 1

    if not raw_intervals:
        return ()

    raw_intervals.sort()
    merged: list[tuple[int, int]] = []
    for start, end in raw_intervals:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            prev_start, prev_end = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end))

    return tuple(SnippetSpan(start=s, end=e) for s, e in merged if e - s >= 2)


_QUESTION_END_RE = re.compile(r"[?？]\s*$")
_INTERROGATIVE_RE = re.compile(
    r"(?:哪里|在哪|哪儿|几点|什么时候|何时|几号|哪天|多少|哪个|什么|怎么|请问|是不是|有没有|"
    r"\b(?:where|when|what|which|who|how)\b)"
)
_INTERROGATIVE_TOKENS = frozenset(
    {
        "哪里",
        "在哪",
        "哪儿",
        "几点",
        "什么时候",
        "何时",
        "几号",
        "哪天",
        "多少",
        "哪个",
        "什么",
        "怎么",
        "请问",
        "where",
        "when",
        "what",
        "which",
        "who",
        "how",
    }
)
_LOCATION_QUERY_RE = re.compile(r"(?:在哪|哪里|哪儿|位置|地址|地方|放哪|\b(?:where|location|address)\b)")
_TIME_QUERY_RE = re.compile(r"(?:几点|什么时候|何时|几号|哪天|日期|时间|多久|\b(?:when|time|date)\b)")
_CODE_QUERY_RE = re.compile(
    r"(?:编号|单号|密码|卡号|账号|工号|学号|号码|"
    r"(?:什么|哪个|哪串|哪组|多少)(?:号码?|编码|码)|\b(?:code|id|number|pin)\b)"
)
_DESTINATION_RE = re.compile(
    r"(?:位于|[停放压挂留存贴藏塞摆]在|[改挪搬移转寄送]到|移至|"
    r"[在从到去][^\s。！？!?，,]{0,8}(?:[一二三四五六七八九十0-9]+[楼层]|前台|入口|出口|门口|旁边|里面|下面|抽屉|[柜箱架]))"
)
_FORMER_LOCATION_RE = re.compile(r"(?:原定|本来|原先|以前)(?:是|要)?(?:在|去)|(?:别|不要|不用)往")
_HOW_QUERY_RE = re.compile(r"怎么|怎样|如何|\bhow\b")
_TIME_ANSWER_RE = re.compile(
    r"(?:\d{1,2}[:：]\d{2}|\d{1,4}[-/.年]\d{1,2}(?:[-/.月]\d{1,2}[日号]?)?|"
    r"[0-9一二三四五六七八九十两半]+[点时分月日号]|"
    r"周[一二三四五六日天]|星期[一二三四五六日天]|上午|下午|晚上|中午|凌晨)"
)
_CODE_ANSWER_RE = re.compile(r"(?:[A-Za-z]{1,6}[-_]?\d{2,}|\d{3,})")


def _is_question_like(norm_text: str) -> bool:
    if _QUESTION_END_RE.search(norm_text) is not None:
        return True
    return _INTERROGATIVE_RE.search(norm_text) is not None


def _answer_evidence(query: str, text: str) -> int:
    """Favor a supplied value over the adjacent sentence that just names the subject."""
    if _is_question_like(text):
        return 0
    if _CODE_QUERY_RE.search(query) and _CODE_ANSWER_RE.search(text):
        return 40
    if _DESTINATION_RE.search(text) and not _FORMER_LOCATION_RE.search(text):
        if _LOCATION_QUERY_RE.search(query):
            return 40
        if _HOW_QUERY_RE.search(query):
            return 18
    if _TIME_QUERY_RE.search(query) and _TIME_ANSWER_RE.search(text):
        return 20
    return 0


def _score_message(
    msg: ChunkMessage,
    index: int,
    query_tokens: Sequence[str],
    *,
    query_norm: str = "",
) -> tuple[float, int, int]:
    norm_text = normalize_search_text(msg.text)
    matched_chars = 0
    matched_terms = 0
    seen_spans: list[tuple[int, int]] = []
    for term in query_tokens:
        if term in _INTERROGATIVE_TOKENS:
            continue
        idx = norm_text.find(term)
        if idx >= 0:
            span = (idx, idx + len(term))
            if not any(s <= span[0] and span[1] <= e for s, e in seen_spans):
                seen_spans.append(span)
                matched_terms += 1
                matched_chars += len(term)

    meaningful = [
        ch for ch in norm_text if unicodedata.category(ch).startswith(("L", "N"))
    ]
    unique_meaningful = len(set(meaningful))
    density = unique_meaningful * 0.5 + min(len(meaningful), 60) * 0.2
    score = matched_terms * 10.0 + matched_chars * 2.0 + density

    is_question = _is_question_like(norm_text)
    if is_question:
        score -= 14.0
    elif query_norm:
        score += _answer_evidence(query_norm, norm_text)

    return (score, -msg.created_at, -index)


def _truncate_text(text: str, max_chars: int, query: str = "") -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    spans = find_accidental_match_spans(text, query)
    best = max(spans, key=lambda span: span.end - span.start, default=None)
    if best is not None and best.end > max_chars - 1 and max_chars > 3:
        size = max_chars - 2
        start = min(max(0, best.start - size // 3), len(text) - (max_chars - 1))
        if start + max_chars - 1 >= len(text):
            return "…" + text[start:]
        return "…" + text[start:start + size] + "…"
    return text[: max_chars - 1].rstrip() + "…"


def select_snippet(
    messages: Sequence[ChunkMessage],
    query: str,
    *,
    max_chars: int = DEFAULT_SNIPPET_MAX_CHARS,
) -> SnippetSelection:
    """Select 1-2 highest-density core messages (preferring query overlap) without model calls."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not messages:
        return SnippetSelection(
            anchor_record_key="",
            preview_text="",
            core_record_keys=(),
            lines=(),
            overlap_spans=(),
        )

    non_fillers = [(idx, msg) for idx, msg in enumerate(messages) if not is_greeting_or_filler(msg.text)]
    candidates = non_fillers if non_fillers else list(enumerate(messages))

    query_norm = normalize_search_text(query).strip()
    query_tokens = (
        _query_terms(query_norm)
        if len(query.strip()) >= 2 and len(query_norm) >= 2
        else []
    )

    best_orig_idx, best_msg = max(
        candidates,
        key=lambda item: _score_message(item[1], item[0], query_tokens, query_norm=query_norm),
    )

    chosen_indices: list[int] = [best_orig_idx]
    eligible_set = {idx for idx, _ in candidates}
    if len(best_msg.text) < 40:
        for neighbor in (best_orig_idx + 1, best_orig_idx - 1):
            if neighbor in eligible_set and neighbor != best_orig_idx:
                combined_len = len(best_msg.text) + 1 + len(messages[neighbor].text)
                if combined_len <= max_chars:
                    chosen_indices.append(neighbor)
                    break

    chosen_indices.sort()
    selected_msgs = [messages[idx] for idx in chosen_indices]

    if len(selected_msgs) == 1 and len(selected_msgs[0].text) > max_chars:
        line_text = _truncate_text(selected_msgs[0].text, max_chars, query)
        spans = find_accidental_match_spans(line_text, query)
        lines = (
            SnippetLine(
                record_key=selected_msgs[0].record_key,
                sender_display_name=selected_msgs[0].sender_display_name,
                is_self=selected_msgs[0].is_self,
                text=line_text,
                is_core=True,
                overlap_spans=spans,
            ),
        )
        return SnippetSelection(
            anchor_record_key=best_msg.record_key,
            preview_text=line_text,
            core_record_keys=(selected_msgs[0].record_key,),
            lines=lines,
            overlap_spans=spans,
        )

    line_objs: list[SnippetLine] = []
    for msg in selected_msgs:
        line_spans = find_accidental_match_spans(msg.text, query)
        line_objs.append(
            SnippetLine(
                record_key=msg.record_key,
                sender_display_name=msg.sender_display_name,
                is_self=msg.is_self,
                text=msg.text,
                is_core=True,
                overlap_spans=line_spans,
            )
        )

    preview_text = _truncate_text("\n".join(line.text for line in line_objs), max_chars)
    preview_spans = find_accidental_match_spans(preview_text, query)
    return SnippetSelection(
        anchor_record_key=best_msg.record_key,
        preview_text=preview_text,
        core_record_keys=tuple(m.record_key for m in selected_msgs),
        lines=tuple(line_objs),
        overlap_spans=preview_spans,
    )


def clip_messages_for_query(
    messages: list[ChunkMessage], query: str, *, date_from: int | None, date_to: int | None,
) -> list[ChunkMessage]:
    """Keep a partial chunk only if its in-range messages still support the match."""
    selected = [
        message for message in messages
        if (date_from is None or message.created_at >= date_from)
        and (date_to is None or message.created_at <= date_to)
    ]
    if not selected or len(selected) == len(messages):
        return selected
    anchor = select_snippet(messages, query).anchor_record_key
    if any(message.record_key == anchor for message in selected):
        return selected
    normalized = normalize_search_text(query).strip()
    terms = [term for term in _query_terms(normalized) if term not in _INTERROGATIVE_TOKENS]
    for message in selected:
        text = normalize_search_text(message.text)
        if not is_greeting_or_filler(text) and (
            any(term in text for term in terms) or _answer_evidence(normalized, text)
        ):
            return selected
    return []


__all__ = [
    "clip_messages_for_query",
    "DEFAULT_SNIPPET_MAX_CHARS",
    "find_accidental_match_spans",
    "is_greeting_or_filler",
    "select_snippet",
]
