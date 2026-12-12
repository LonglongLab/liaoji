"""Shared pure-Python Markdown/ZIP exporter for WeChat favorites (local & remote BFF).

Zero imports from `chat_archive.local` or any decryption adapter so both the desktop
and self-hosted remote server share the exact same Markdown output format.
"""

from __future__ import annotations

import io
import json
import re
import time
import urllib.parse
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast


@dataclass(frozen=True)
class MarkdownFavoriteAttachment:
    ordinal: int
    kind: str
    file_name: str | None
    cache_status: str


@dataclass(frozen=True)
class MarkdownFavoriteArticle:
    status: str
    article_title: str | None
    author: str | None
    content_text: str | None


@dataclass(frozen=True)
class MarkdownFavoriteRecord:
    id: str
    title: str
    type_label: str
    favorited_at: int
    source_display_name: str | None
    source_url: str | None
    source_deleted: bool
    content_text: str
    payload_json: str | None = None
    attachments: tuple[MarkdownFavoriteAttachment, ...] = ()
    article_snapshot: MarkdownFavoriteArticle | None = None
    tags: tuple[str, ...] = ()


def safe_markdown_filename(title: str, fallback: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (title or "").strip()).strip(" .")
    if cleaned:
        return cleaned[:60]
    cleaned_fallback = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (fallback or "").strip()).strip(" .")
    return cleaned_fallback[:60] or "favorite"


def _format_favorited_time(ts: int) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(max(0, int(ts or 0))))
    except (OSError, OverflowError, ValueError):
        return "1970-01-01 00:00"


def render_favorite_markdown(item: MarkdownFavoriteRecord) -> str:
    ts_str = _format_favorited_time(item.favorited_at)
    lines = [f"# {item.title or item.type_label}", ""]
    lines.append(f"- 类型：{item.type_label}")
    lines.append(f"- 收藏时间：{ts_str}")
    if item.source_display_name:
        lines.append(f"- 来源：{item.source_display_name}")
    if item.tags:
        lines.append(f"- 标签：{'、'.join(item.tags)}")
    if item.source_url:
        lines.append(f"- 链接：{item.source_url}")
    if item.source_deleted:
        lines.append("- 归档状态：微信中已删除，聊册已保留归档副本")
    lines.append("")

    if item.content_text.strip():
        lines.append(item.content_text.strip())
        lines.append("")

    if item.payload_json:
        try:
            parsed: object = json.loads(item.payload_json)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            parsed_map = cast(dict[str, object], parsed)
            finder = parsed_map.get("finder")
            if isinstance(finder, dict):
                fmap = cast(dict[str, object], finder)
                f_author = str(fmap.get("author") or "").strip()
                f_count = fmap.get("feed_count")
                if f_author:
                    lines.append(f"- 作者：{f_author}")
                if isinstance(f_count, int) and not isinstance(f_count, bool) and f_count > 0:
                    lines.append(f"- 包含视频：{f_count} 个")
                if f_author or (isinstance(f_count, int) and f_count > 0):
                    lines.append("")
            records = parsed_map.get("records")
            if isinstance(records, list) and records:
                lines.append("## 聊天记录")
                lines.append("")
                for raw_entry in cast(list[object], records):
                    if not isinstance(raw_entry, dict):
                        continue
                    entry = cast(dict[str, object], raw_entry)
                    sender = str(entry.get("sender") or "成员")
                    when = str(entry.get("time") or "")
                    text = str(entry.get("text") or "")
                    header = f"**{sender}**" + (f" ({when})" if when else "")
                    lines.append(f"- {header}：{text}")
                lines.append("")

    art = item.article_snapshot
    if art is not None and art.status == "ready" and art.content_text:
        lines.append("## 已留存文章正文")
        lines.append("")
        if art.author:
            lines.append(f"> 作者：{art.author}")
            lines.append("")
        lines.append(art.content_text.strip())
        lines.append("")

    if item.attachments:
        lines.append("## 附件清单")
        lines.append("")
        for att in item.attachments:
            label = att.file_name or f"{att.kind}-{att.ordinal + 1}"
            state = "已归档" if att.cache_status == "ready" else "未缓存"
            lines.append(f"- [{att.kind}] {label}（{state}）")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_favorites_markdown_bundle(
    items: Sequence[MarkdownFavoriteRecord],
) -> tuple[bytes, str, str]:
    """Build single `.md` or multi-item `.zip` bundle in memory."""
    if len(items) == 1:
        item = items[0]
        md = render_favorite_markdown(item)
        filename = f"{safe_markdown_filename(item.title, item.id)}.md"
        return md.encode("utf-8"), "text/markdown; charset=utf-8", filename

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        index_lines = ["# 微信收藏导出清单", ""]
        for idx, item in enumerate(items, 1):
            stem = safe_markdown_filename(item.title, item.id)
            md_name = f"{idx:03d}_{stem}.md"
            zf.writestr(md_name, render_favorite_markdown(item).encode("utf-8"))
            encoded_md = urllib.parse.quote(md_name)
            index_lines.append(f"{idx}. [{item.title or item.type_label}]({encoded_md})")
        zf.writestr("INDEX.md", ("\n".join(index_lines) + "\n").encode("utf-8"))
    return buf.getvalue(), "application/zip", "wechat-favorites.zip"
