/**
 * 关键词高亮的唯一一份实现。
 *
 * 在 PSU-2.66 之前这段算法有两份几乎逐行相同的副本（`SearchHitCard` 的
 * `highlightedSummary` 与 `SearchFileRow` 的 `nameParts`），全局搜索页要用时
 * 差点成为第三份。
 *
 * - 空关键词 = 整段一片、不高亮；
 * - 归一化口径对齐后端 `normalize_search_text`：整串 NFKC + Unicode 完整大小写折叠
 *   （含 `ß`→`ss`、`ς`→`σ`、`ᾳ`→`αι` 等），并在匹配时保留归一化位置回原文区间的映射，
 *   使全角/半角、合字及大小写扩展字符仍按原文字符精确高亮且拼回原文逐字一致；
 * - 同一段里的多处命中全部标出，不是只标第一处。
 */
import { MAX_FUZZY_QUERY_LENGTH, matchPinyinSpan } from "@/lib/pinyin";
import {
  buildNormalizedIndex,
  codePointLength,
  normalizeForMatch,
  type MatchSpan,
} from "@/lib/textNormalize";

export interface HighlightPart {
  text: string;
  matched: boolean;
}

const spansToParts = (text: string, spans: readonly MatchSpan[]): HighlightPart[] => {
  if (spans.length === 0) return [{ text, matched: false }];
  const parts: HighlightPart[] = [];
  let cursor = 0;
  for (const span of spans) {
    if (span.start > cursor) {
      parts.push({ text: text.slice(cursor, span.start), matched: false });
    }
    if (span.end > span.start) {
      parts.push({ text: text.slice(span.start, span.end), matched: true });
      cursor = span.end;
    }
  }
  if (cursor < text.length) {
    parts.push({ text: text.slice(cursor), matched: false });
  }
  return parts;
};

const findNormalizedSpans = (text: string, target: string): MatchSpan[] => {
  const fullNorm = normalizeForMatch(text);
  const firstMatch = fullNorm.indexOf(target);
  if (firstMatch < 0) return [];

  const { normalized, starts, ends } = buildNormalizedIndex(text, fullNorm);
  const spans: MatchSpan[] = [];
  let origCursor = 0;
  let normCursor = firstMatch;
  while (normCursor < normalized.length && origCursor < text.length) {
    const matchAt = normalized.indexOf(target, normCursor);
    if (matchAt < 0) break;
    const origStart = starts[matchAt] ?? origCursor;
    const origEnd = ends[matchAt + target.length - 1] ?? text.length;
    if (origStart < origCursor) {
      normCursor = matchAt + 1;
      continue;
    }
    spans.push({ start: origStart, end: origEnd });
    origCursor = origEnd;
    normCursor = matchAt + target.length;
    while (normCursor < starts.length && (starts[normCursor] ?? origCursor) < origCursor) {
      normCursor += 1;
    }
  }
  return spans;
};

const isSubsequenceText = (text: string, needle: string): boolean => {
  let pos = 0;
  for (const ch of needle) {
    const found = text.indexOf(ch, pos);
    if (found < 0) return false;
    pos = found + ch.length;
  }
  return true;
};

const findSubsequenceSpans = (text: string, target: string): MatchSpan[] => {
  if (target.length === 0 || codePointLength(target) > MAX_FUZZY_QUERY_LENGTH) return [];
  const fullNorm = normalizeForMatch(text);
  if (!isSubsequenceText(fullNorm, target)) return [];

  const { normalized, starts, ends } = buildNormalizedIndex(text, fullNorm);
  const rawSpans: MatchSpan[] = [];
  let pos = 0;
  for (const ch of target) {
    const found = normalized.indexOf(ch, pos);
    if (found < 0) return [];
    const origStart = starts[found] ?? 0;
    const origEnd = ends[found + ch.length - 1] ?? text.length;
    rawSpans.push({ start: origStart, end: origEnd });
    pos = found + ch.length;
  }

  const merged: MatchSpan[] = [];
  for (const span of rawSpans) {
    const prev = merged[merged.length - 1];
    if (prev !== undefined && span.start <= prev.end) {
      prev.end = Math.max(prev.end, span.end);
    } else {
      merged.push({ start: span.start, end: span.end });
    }
  }
  return merged;
};

export const highlightParts = (
  text: string,
  query: string | null | undefined,
): HighlightPart[] => {
  const whole: HighlightPart[] = [{ text, matched: false }];
  const target = normalizeForMatch((query ?? "").trim());
  if (target === "" || text === "") return whole;

  const spans = findNormalizedSpans(text, target);
  return spansToParts(text, spans);
};

/**
 * 名录名称高亮（PSU-2.290）：字面连续命中优先；未连续字面命中时按连续拼音映射高亮
 * 对应汉字；若仍未命中则按字面子序列标出离散命中字（如「示软」→「示例软件」中的「示」「软」）。
 *
 * 与消息正文专用的 `highlightParts` 刻意分离，避免英文/首字母或跳字查询把聊天记录正文里的
 * 无关汉字误标亮。
 */
export const highlightDirectoryParts = (
  text: string,
  query: string | null | undefined,
): HighlightPart[] => {
  const literal = highlightParts(text, query);
  if (literal.some((part) => part.matched)) return literal;

  const pinyinSpan = matchPinyinSpan(text, query);
  if (pinyinSpan !== null) {
    const [start, end] = pinyinSpan;
    if (start >= 0 && end > start && end <= text.length) {
      return spansToParts(text, [{ start, end }]);
    }
  }

  const target = normalizeForMatch((query ?? "").trim());
  if (target === "" || text === "") return literal;
  const subseqSpans = findSubsequenceSpans(text, target);
  return subseqSpans.length > 0 ? spansToParts(text, subseqSpans) : literal;
};

/**
 * 以首个命中的关键词为锚点截取预览窗口，避免长语音转写（60 秒可达数百字）
 * 被列表 1–2 行截断时把命中词截到不可见区域。
 *
 * 定位规则与 `highlightParts` 共用整串 NFKC + 大小写折叠的原文区间映射；
 * 仅在首个命中位于 `leadingChars` 之后时前置省略号，否则保留原文开头。
 */
export const excerptAroundQuery = (
  text: string,
  query: string | null | undefined,
  leadingChars = 18,
): string => {
  const normalized = text.replace(/\s+/g, " ").trim();
  if (normalized === "") return "";
  const target = normalizeForMatch((query ?? "").replace(/\s+/g, " ").trim());
  if (target === "") return normalized;

  const spans = findNormalizedSpans(normalized, target);
  const first = spans[0];
  if (first === undefined) return normalized;

  const lead = Math.max(0, Math.floor(leadingChars));
  if (first.start <= lead) return normalized;

  let start = first.start - lead;
  const code = normalized.charCodeAt(start);
  if (code >= 0xdc00 && code <= 0xdfff && start + 1 < normalized.length) {
    start += 1;
  }
  return `…${normalized.slice(start)}`;
};
