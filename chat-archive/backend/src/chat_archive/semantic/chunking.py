"""Deterministic conversation chunking and session-bounded dirty-window re-chunking."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence

from chat_archive.domain.app_card import CARD_LABELS, AppCard, AppCardItem, card_from_json
from chat_archive.ports.metadata import StoredRecord
from chat_archive.semantic.models import ChunkMessage, SemanticChunk
from chat_archive.semantic.snippet import is_greeting_or_filler

CHUNK_MAX_GAP_SECONDS = 900
CHUNK_MAX_CHARS = 320
CHUNK_MAX_MESSAGES = 12
CHUNK_OVERLAP_MESSAGES = 2
CHUNK_MIN_EFFECTIVE_CHARS = 15
CHUNK_MIN_SHORT_FACT_CHARS = 5
QUOTE_CONTEXT_MAX_CHARS = 200
MERGED_FORWARD_MAX_CHARS = 300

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


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_SOURCE_LINE_RE = re.compile(r"^来源[：:]")
_SPEAKER_DISALLOWED_PUNCT_RE = re.compile(r"[。！？!?，,；;\n\r]")
_MERGED_FORWARD_GENERIC_TITLE_RE = re.compile(r"^(?:群聊的聊天记录|.+?的聊天记录|聊天记录|\d+条(?:消息)?)$")
_LEGACY_FILE_META_SUFFIX_RE = re.compile(r"\s*\|\s*(?:md5|sha\d*|size)\s*:.*$", re.IGNORECASE)
_LEGACY_CARD_TYPE_PREFIX_RE = re.compile(r"^type\s*=\s*\d+(?:\s*[：:]\s*|\s*$)", re.IGNORECASE)
_QUOTE_PREFIX_RE = re.compile(r"^\[引用\](?:\s*)")
_QUOTE_BRACKET_BODY_RE = re.compile(r"^\[引用[：:]\s*([^\]]+)\]\s*(.*)$")
_QUOTE_BRACKET_SPEAKER_RE = re.compile(r"^\[引用\s+([^\]：:]+?)[：:]\s*([^\]]+)\]\s*(.*)$")
_QUOTE_BRACKET_BARE_SPEAKER_RE = re.compile(r"^\[引用\s+([^\]：:]+?)\]\s*(.*)$")
_FILE_PREFIX_RE = re.compile(r"^\[文件\](?:[：:]|\s)*")
_FILE_BRACKET_RE = re.compile(r"^\[文件(?:[：:]\s*|\s+)([^\]]+)\]\s*(.*)$")
_LINK_PREFIX_RE = re.compile(r"^\[链接\](?:[：:]|\s)*")
_LINK_BRACKET_RE = re.compile(r"^\[链接(?:[：:]\s*|\s+)([^\]]+)\]\s*(.*)$")
_FORWARD_PREFIX_RE = re.compile(r"^\[聊天记录\](?:[：:]|\s)*")
_FORWARD_BRACKET_RE = re.compile(r"^\[聊天记录(?:[：:]\s*|\s+)([^\]]+)\]\s*(.*)$")
_CURATED_APP_PREFIX_RE = re.compile(r"^\[(小程序|卡片|视频号|位置)\](?:[：:]|\s)*")
_CURATED_APP_BRACKET_RE = re.compile(r"^\[(小程序|卡片|视频号|位置)(?:[：:]\s*|\s+)([^\]]+)\]\s*(.*)$")
_NOISE_APP_PREFIX_RE = re.compile(
    r"^\[(?:通话|红包|群收款|转账|名片|拍一拍|图片|语音|视频|应用消息|未知消息)(?:\]|[：:\s][^\]]*\])"
)
_NOISE_APP_KINDS = frozenset(
    {
        "voip",
        "redpacket",
        "group_payment",
        "transfer",
        "business_card",
        "pat",
        "image",
        "voice",
        "video",
    }
)
_CURATED_SIMPLE_APP_KINDS = frozenset({"miniprogram", "card", "channel", "location"})
_NONTEXT_PLACEHOLDER_TOKENS = _EXACT_PLACEHOLDER_TOKENS | frozenset(
    {
        "[消息]",
        "[通话]",
        "[群收款]",
        "[小程序]",
        "[视频号]",
        "[卡片]",
        "[聊天记录]",
        "[引用]",
    }
)
_GENERIC_CARD_TITLES = frozenset(CARD_LABELS.values()) | frozenset(
    {"应用消息", "未知消息", "消息"}
)
_EXCLUDED_REPLY_PREVIEW_TYPES = frozenset(
    {"image", "video", "audio", "emoji", "system", "contact", "unknown"}
)


def _strip_urls(text: str) -> str:
    return _URL_RE.sub(" ", text)


def _clean_nontext_fragment(text: str, *, strip_urls: bool = True) -> str:
    raw = _strip_urls(text) if strip_urls else text
    cleaned = _WHITESPACE_RE.sub(" ", _clean_raw_text(raw)).strip()
    if not cleaned:
        return ""
    if (
        cleaned in _NONTEXT_PLACEHOLDER_TOKENS
        or _NOISE_APP_PREFIX_RE.match(cleaned) is not None
        or is_noise_or_emoji_only(cleaned)
    ):
        return ""
    return cleaned


def _truncate_clean(text: str, max_chars: int) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", _clean_raw_text(text)).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rstrip()


def _strip_leading_speaker(line: str, *, allow_ascii_colon: bool = False) -> str:
    """Strip a WeChat `speaker：body` prefix without leaking nicknames into embeddings."""
    sep: str | None = None
    if "：" in line:
        sep = "："
    elif allow_ascii_colon and ":" in line:
        colon_idx = line.find(":")
        # Avoid splitting `http://`, `https://`, or clock timestamps like `10:30`.
        head_probe = line[:colon_idx].strip()
        if (
            not line[colon_idx:].startswith("://")
            and head_probe
            and not head_probe.isdigit()
        ):
            sep = ":"
    if sep is None:
        return _clean_nontext_fragment(line)
    head, tail = line.split(sep, 1)
    head_clean = _clean_raw_text(head)
    tail_clean = _clean_raw_text(tail)
    # If the quoted/forwarded target is pure media/placeholder noise, drop the entire line
    # instead of falling back to the speaker nickname.
    if (
        not tail_clean
        or tail_clean in _NONTEXT_PLACEHOLDER_TOKENS
        or _NOISE_APP_PREFIX_RE.match(tail_clean) is not None
        or is_noise_or_emoji_only(tail_clean)
    ):
        return ""
    if (
        head_clean
        and len(head_clean) <= 32
        and _SPEAKER_DISALLOWED_PUNCT_RE.search(head_clean) is None
    ):
        return _clean_nontext_fragment(tail_clean)
    return _clean_nontext_fragment(line)


def _strip_file_wrapper(raw: str) -> str:
    candidate = raw.strip()
    bracket_match = _FILE_BRACKET_RE.match(candidate)
    if bracket_match is not None:
        inner = bracket_match.group(1).strip()
        tail = bracket_match.group(2).strip()
        candidate = f"{inner} {tail}".strip() if tail else inner
    else:
        candidate = _FILE_PREFIX_RE.sub("", candidate).strip()
    return _LEGACY_FILE_META_SUFFIX_RE.sub("", candidate).strip()


def _strip_link_wrapper(line: str) -> str:
    candidate = line.strip()
    bracket_match = _LINK_BRACKET_RE.match(candidate)
    if bracket_match is not None:
        inner = bracket_match.group(1).strip()
        tail = bracket_match.group(2).strip()
        return f"{inner} {tail}".strip() if tail else inner
    return _LINK_PREFIX_RE.sub("", candidate).strip()


def _strip_curated_app_wrapper(line: str) -> tuple[bool, str]:
    candidate = line.strip()
    if _CURATED_APP_PREFIX_RE.match(candidate) is not None:
        return True, _CURATED_APP_PREFIX_RE.sub("", candidate).strip()
    bracket_match = _CURATED_APP_BRACKET_RE.match(candidate)
    if bracket_match is not None:
        kind_label = bracket_match.group(1)
        inner = bracket_match.group(2).strip()
        tail = bracket_match.group(3).strip()
        if kind_label == "卡片":
            inner = _LEGACY_CARD_TYPE_PREFIX_RE.sub("", inner).strip()
        combined = f"{inner} {tail}".strip() if (inner and tail) else (inner or tail)
        return True, combined
    return False, candidate


def _clean_card_title(title: str | None, *, kind: str) -> str:
    cleaned = _clean_nontext_fragment(title or "")
    if not cleaned:
        return ""
    label = CARD_LABELS.get(kind)
    if cleaned == label or cleaned in _GENERIC_CARD_TITLES:
        return ""
    return cleaned


def _extract_file_text(card: AppCard | None, record: StoredRecord | None) -> str | None:
    if card is not None and card.kind == "file":
        title = _clean_card_title(card.title, kind="file")
        if title:
            return title
    if record is None:
        return None
    if record.attachment_file_name:
        fname = _clean_nontext_fragment(record.attachment_file_name, strip_urls=False)
        if fname and fname not in _GENERIC_CARD_TITLES:
            return fname
    raw = _clean_raw_text(record.content_text or "")
    if raw:
        stripped = _strip_file_wrapper(raw)
        cleaned = _clean_nontext_fragment(stripped, strip_urls=False)
        if cleaned and cleaned not in _GENERIC_CARD_TITLES:
            return cleaned
    return None


def _extract_link_raw_text(raw: str) -> str | None:
    parts: list[str] = []
    for idx, line in enumerate(raw.splitlines()):
        candidate = _strip_link_wrapper(line) if idx == 0 else line.strip()
        if not candidate or _SOURCE_LINE_RE.match(candidate) is not None:
            continue
        cleaned = _clean_nontext_fragment(candidate)
        if cleaned and cleaned not in _GENERIC_CARD_TITLES and cleaned not in parts:
            parts.append(cleaned)
    combined = "\n".join(parts)
    if not combined or is_noise_or_emoji_only(combined):
        return None
    return combined


def _extract_link_text(card: AppCard | None, record: StoredRecord | None) -> str | None:
    if card is not None and card.kind == "link":
        parts: list[str] = []
        title = _clean_card_title(card.title, kind="link")
        if title:
            parts.append(title)
        subtitle = _clean_nontext_fragment(card.subtitle or "")
        if subtitle and subtitle not in parts:
            parts.append(subtitle)
        combined = "\n".join(parts)
        if not combined or is_noise_or_emoji_only(combined):
            return None
        return combined
    if record is not None:
        return _extract_link_raw_text(_clean_raw_text(record.content_text or ""))
    return None


def _collect_forward_parts(items: Sequence[AppCardItem], *, depth: int = 0) -> list[str]:
    if depth > 2:
        return []
    parts: list[str] = []
    for item in items:
        if item.nested is not None and item.nested.items:
            nested_title = _clean_nontext_fragment(item.nested.title or "")
            if (
                nested_title
                and nested_title not in _GENERIC_CARD_TITLES
                and _MERGED_FORWARD_GENERIC_TITLE_RE.match(nested_title) is None
            ):
                parts.append(nested_title)
            parts.extend(_collect_forward_parts(item.nested.items, depth=depth + 1))
            continue
        if item.kind == "record":
            if item.text:
                for digest_line in _clean_raw_text(item.text).splitlines():
                    cleaned_line = _strip_leading_speaker(
                        digest_line.strip(), allow_ascii_colon=True
                    )
                    if cleaned_line and cleaned_line not in _GENERIC_CARD_TITLES:
                        parts.append(cleaned_line)
            continue
        if item.kind == "file":
            candidate = _clean_nontext_fragment(
                _strip_file_wrapper(item.file_name or item.text or ""),
                strip_urls=False,
            )
            if candidate and candidate not in _GENERIC_CARD_TITLES:
                parts.append(candidate)
        elif item.kind in ("image", "video", "voice", "sticker"):
            continue
        else:
            if item.text:
                cleaned = _clean_nontext_fragment(item.text)
                if cleaned and cleaned not in _GENERIC_CARD_TITLES:
                    parts.append(cleaned)
    return parts


def _cap_joined_parts(parts: Sequence[str], max_chars: int) -> str:
    kept: list[str] = []
    seen: set[str] = set()
    used = 0
    for part in parts:
        if not part or part in seen:
            continue
        sep = 1 if kept else 0
        remaining = max_chars - used - sep
        if remaining <= 0:
            break
        if len(part) <= remaining:
            kept.append(part)
            seen.add(part)
            used += sep + len(part)
        else:
            clipped = part[:remaining].rstrip()
            if clipped and not is_noise_or_emoji_only(clipped):
                kept.append(clipped)
            break
    return "\n".join(kept)


def _extract_merged_forward_text(card: AppCard) -> str | None:
    parts: list[str] = []
    title = _clean_nontext_fragment(card.title or "")
    if (
        title
        and title not in _GENERIC_CARD_TITLES
        and _MERGED_FORWARD_GENERIC_TITLE_RE.match(title) is None
    ):
        parts.append(title)
    parts.extend(_collect_forward_parts(card.items))
    combined = _cap_joined_parts(parts, MERGED_FORWARD_MAX_CHARS)
    if not combined or is_noise_or_emoji_only(combined):
        return None
    return combined


def _extract_merged_forward_raw_text(raw: str, *, max_chars: int = MERGED_FORWARD_MAX_CHARS) -> str | None:
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return None
    parts: list[str] = []
    first = lines[0]
    bracket_match = _FORWARD_BRACKET_RE.match(first)
    if bracket_match is not None:
        head = bracket_match.group(1).strip()
        tail = bracket_match.group(2).strip()
        head = f"{head} {tail}".strip() if tail else head
    else:
        head = _FORWARD_PREFIX_RE.sub("", first).strip()
    head = re.sub(r"\s*·\s*\d+条\s*$", "", head).strip()
    head_clean = _clean_nontext_fragment(head)
    if (
        head_clean
        and head_clean not in _GENERIC_CARD_TITLES
        and _MERGED_FORWARD_GENERIC_TITLE_RE.match(head_clean) is None
    ):
        parts.append(head_clean)
    for item_line in lines[1:]:
        if item_line.startswith("引用："):
            cleaned_item = _strip_leading_speaker(item_line[len("引用：") :].strip())
        else:
            cleaned_item = _strip_leading_speaker(item_line)
        if cleaned_item:
            parts.append(cleaned_item)
    combined = _cap_joined_parts(parts, max_chars)
    if not combined or is_noise_or_emoji_only(combined):
        return None
    return combined


def _extract_curated_app_raw_text(raw: str) -> str | None:
    parts: list[str] = []
    for idx, line in enumerate(raw.splitlines()):
        if idx == 0:
            matched, candidate = _strip_curated_app_wrapper(line)
            if not matched:
                return None
        else:
            candidate = line.strip()
        if not candidate or _SOURCE_LINE_RE.match(candidate) is not None:
            continue
        cleaned = _clean_nontext_fragment(candidate)
        if cleaned and cleaned not in _GENERIC_CARD_TITLES and cleaned not in parts:
            parts.append(cleaned)
    combined = "\n".join(parts)
    if not combined or is_noise_or_emoji_only(combined):
        return None
    return combined


def _extract_quote_raw_parts(raw: str) -> tuple[str, str]:
    """Parse raw `[引用...]` text into `(reply_body, quoted_context)` without speakers."""
    raw_lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not raw_lines:
        return "", ""
    reply_body = ""
    quoted_parts: list[str] = []
    first_line = raw_lines[0]
    m_speaker = _QUOTE_BRACKET_SPEAKER_RE.match(first_line)
    m_body = _QUOTE_BRACKET_BODY_RE.match(first_line)
    m_bare_speaker = _QUOTE_BRACKET_BARE_SPEAKER_RE.match(first_line)
    if _QUOTE_PREFIX_RE.match(first_line) is not None:
        first = _QUOTE_PREFIX_RE.sub("", first_line).strip()
        if first and first not in _GENERIC_CARD_TITLES:
            reply_body = _clean_nontext_fragment(first)
    elif m_speaker is not None:
        quoted_clean = _clean_nontext_fragment(m_speaker.group(2))
        if quoted_clean and quoted_clean not in _GENERIC_CARD_TITLES:
            quoted_parts.append(quoted_clean)
        tail = m_speaker.group(3).strip()
        if tail and tail not in _GENERIC_CARD_TITLES:
            reply_body = _clean_nontext_fragment(tail)
    elif m_body is not None:
        inner = _clean_nontext_fragment(m_body.group(1))
        tail = m_body.group(2).strip()
        if tail:
            reply_body = _clean_nontext_fragment(tail)
            if inner and inner not in _GENERIC_CARD_TITLES:
                quoted_parts.append(inner)
        elif inner and inner not in _GENERIC_CARD_TITLES:
            reply_body = inner
    elif m_bare_speaker is not None:
        # Legacy `[引用 张三] 回复` has only speaker inside brackets; keep only trailing reply.
        tail = m_bare_speaker.group(2).strip()
        if tail and tail not in _GENERIC_CARD_TITLES:
            reply_body = _clean_nontext_fragment(tail)
    else:
        if first_line not in _GENERIC_CARD_TITLES:
            reply_body = _clean_nontext_fragment(first_line)

    for extra in raw_lines[1:]:
        if _SOURCE_LINE_RE.match(extra) is not None:
            continue
        cleaned_extra = _strip_leading_speaker(extra)
        if cleaned_extra:
            quoted_parts.append(cleaned_extra)
    quoted_context = (
        _truncate_clean(" ".join(quoted_parts), QUOTE_CONTEXT_MAX_CHARS)
        if quoted_parts
        else ""
    )
    return reply_body, quoted_context


def _extract_curated_card_text(
    card: AppCard,
    record: StoredRecord | None,
    *,
    allow_quote: bool = True,
) -> str | None:
    if card.kind in _NOISE_APP_KINDS:
        return None
    if card.kind == "quote":
        if not allow_quote or record is None:
            return _clean_card_title(card.title, kind="quote") or None
        return _extract_quote_text(card, record)
    if card.kind == "file":
        return _extract_file_text(card, record)
    if card.kind == "link":
        return _extract_link_text(card, record)
    if card.kind == "merged_forward":
        return _extract_merged_forward_text(card)
    if card.kind in _CURATED_SIMPLE_APP_KINDS:
        parts: list[str] = []
        title = _clean_card_title(card.title, kind=card.kind)
        if title:
            parts.append(title)
        subtitle = _clean_nontext_fragment(card.subtitle or "")
        if subtitle and subtitle not in parts:
            parts.append(subtitle)
        combined = "\n".join(parts)
        if not combined or is_noise_or_emoji_only(combined):
            return None
        return combined
    return None


def _extract_reply_preview_context(record: StoredRecord) -> str:
    preview = record.reply_preview
    if preview is None:
        return ""
    if preview.message_type in _EXCLUDED_REPLY_PREVIEW_TYPES:
        return ""
    raw = _clean_raw_text(preview.content_text or "")
    if not raw or _NOISE_APP_PREFIX_RE.match(raw) is not None:
        return ""
    if raw.startswith("[聊天记录"):
        fwd = _extract_merged_forward_raw_text(raw, max_chars=QUOTE_CONTEXT_MAX_CHARS)
        return _truncate_clean(fwd.replace("\n", " "), QUOTE_CONTEXT_MAX_CHARS) if fwd else ""
    if preview.message_type == "quote" or raw.startswith("[引用"):
        reply_body, quoted_ctx = _extract_quote_raw_parts(raw)
        pieces = [p for p in (reply_body, quoted_ctx) if p]
        return _truncate_clean(" ".join(pieces), QUOTE_CONTEXT_MAX_CHARS) if pieces else ""
    if preview.message_type == "file" or raw.startswith("[文件"):
        fname = _clean_nontext_fragment(_strip_file_wrapper(raw), strip_urls=False)
        if not fname or fname in _GENERIC_CARD_TITLES:
            return ""
        return _truncate_clean(fname, QUOTE_CONTEXT_MAX_CHARS)
    if preview.message_type == "link" or raw.startswith("[链接"):
        link_txt = _extract_link_raw_text(raw)
        return _truncate_clean(link_txt.replace("\n", " "), QUOTE_CONTEXT_MAX_CHARS) if link_txt else ""
    if (
        _CURATED_APP_PREFIX_RE.match(raw) is not None
        or _CURATED_APP_BRACKET_RE.match(raw) is not None
    ):
        app_txt = _extract_curated_app_raw_text(raw)
        return _truncate_clean(app_txt.replace("\n", " "), QUOTE_CONTEXT_MAX_CHARS) if app_txt else ""
    if preview.message_type == "app":
        # Untagged/unknown app preview (e.g. legacy pat text without brackets): stay safe and skip.
        return ""
    lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or _SOURCE_LINE_RE.match(stripped) is not None:
            continue
        cleaned = _clean_nontext_fragment(stripped)
        if cleaned and cleaned not in _GENERIC_CARD_TITLES:
            lines.append(cleaned)
    return _truncate_clean(" ".join(lines), QUOTE_CONTEXT_MAX_CHARS)


def _extract_quote_text(card: AppCard | None, record: StoredRecord) -> str | None:
    reply_body = ""
    quoted_context = ""
    quoted_suppressed = False

    if card is not None and card.kind == "quote":
        reply_body = _clean_card_title(card.title, kind="quote")
        if card.quoted is not None:
            if card.quoted.kind in _NOISE_APP_KINDS:
                quoted_suppressed = True
            else:
                nested_text = _extract_curated_card_text(card.quoted, None, allow_quote=False)
                if nested_text:
                    quoted_context = _truncate_clean(nested_text, QUOTE_CONTEXT_MAX_CHARS)
        elif card.subtitle:
            sub = _clean_raw_text(card.subtitle)
            if "：" in sub:
                cleaned_sub = _strip_leading_speaker(sub)
                if cleaned_sub:
                    quoted_context = _truncate_clean(cleaned_sub, QUOTE_CONTEXT_MAX_CHARS)
                else:
                    # Quoted target was pure placeholder/noise (e.g. `张三：[图片]`).
                    quoted_suppressed = True
            else:
                # `appmsg._quote` emits a colon-free `subtitle` when `quoted` is None
                # (revoked/unreadable original -> `subtitle = speaker`). Prefer DB
                # `reply_preview`, and never leak a short bare speaker nickname.
                preview_ctx = _extract_reply_preview_context(record)
                if preview_ctx:
                    quoted_context = preview_ctx
                elif record.reply_to_key is None and (
                    len(sub) > 24 or _SPEAKER_DISALLOWED_PUNCT_RE.search(sub) is not None
                ):
                    cleaned_sub = _clean_nontext_fragment(sub)
                    if cleaned_sub:
                        quoted_context = _truncate_clean(cleaned_sub, QUOTE_CONTEXT_MAX_CHARS)
    else:
        raw = _clean_raw_text(record.content_text or "")
        reply_body, quoted_context = _extract_quote_raw_parts(raw)

    if not quoted_context and not quoted_suppressed:
        quoted_context = _extract_reply_preview_context(record)

    parts: list[str] = []
    if reply_body:
        parts.append(reply_body)
    if quoted_context and quoted_context != reply_body:
        parts.append(quoted_context)
    combined = "\n".join(parts)
    if not combined or is_noise_or_emoji_only(combined):
        return None
    return combined


def _extract_app_text(record: StoredRecord) -> str | None:
    if record.app_card_json:
        card = card_from_json(record.app_card_json)
        if card is not None:
            return _extract_curated_card_text(card, record)

    raw = _clean_raw_text(record.content_text or "")
    if not raw or _NOISE_APP_PREFIX_RE.match(raw) is not None:
        return None
    if raw.startswith("[引用"):
        return _extract_quote_text(None, record)
    if raw.startswith("[文件"):
        return _extract_file_text(None, record)
    if raw.startswith("[链接"):
        return _extract_link_text(None, record)
    if raw.startswith("[聊天记录"):
        return _extract_merged_forward_raw_text(raw)
    if (
        _CURATED_APP_PREFIX_RE.match(raw) is not None
        or _CURATED_APP_BRACKET_RE.match(raw) is not None
    ):
        return _extract_curated_app_raw_text(raw)
    return None


def extract_message_text(record: StoredRecord) -> str | None:
    """Extract clean V2a searchable text, or None if ineligible.

    - `text`, `audio` (transcribed), and legacy `None`: unchanged from V1 so
      unchanged passages preserve exact `chunk_id`/text hashes for zero-reembed reuse.
    - `quote`: reply body + truncated quoted context (<= 200 chars), speaker-free.
    - `file`: clean filename without `[文件]` boilerplate.
    - `link`: clean title + summary with URLs and `来源：` stripped.
    - `app`: curated `merged_forward` summary (speaker-free), `miniprogram`, `card`,
      `channel`, and `location`; skips `voip`/`redpacket`/`group_payment`/`transfer`/
      `business_card`/`pat`/media template noise.
    - Never injects `[conversation name]` or speaker nicknames into embedding text.
    """
    msg_type = record.message_type
    if msg_type in (None, "text", "audio"):
        if msg_type == "audio" or (msg_type is None and record.transcript is not None):
            combined = _clean_raw_text(record.transcript.text) if record.transcript is not None else ""
        elif msg_type is None and (record.attachment_refs or record.app_card_json):
            return None
        else:
            combined = _clean_raw_text(record.content_text or "")

        if not combined or is_noise_or_emoji_only(combined, message_type=msg_type):
            return None
        return combined

    card = card_from_json(record.app_card_json) if record.app_card_json else None
    if msg_type == "quote":
        return _extract_quote_text(card, record)
    if msg_type == "file":
        return _extract_file_text(card, record)
    if msg_type == "link":
        return _extract_link_text(card, record)
    if msg_type == "app":
        return _extract_app_text(record)
    return None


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
