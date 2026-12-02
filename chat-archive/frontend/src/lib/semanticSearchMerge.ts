import type { SearchHit, SemanticSearchHit } from "@/api/archiveApi";

export type SemanticUiState =
  | "off"
  | "loading"
  | "building"
  | "ready"
  | "all_overlap"
  | "literal_zero"
  | "empty"
  | "degraded";

export interface SemanticMergeResult {
  readonly dualHitMessageIds: ReadonlySet<string>;
  readonly supplementHits: readonly SemanticSearchHit[];
  readonly overlapCount: number;
  readonly supplementCount: number;
}

export interface SemanticSnippetPart {
  readonly text: string;
  readonly layer: "muted" | "core" | "overlap";
}

interface LiteralBucketEntry {
  readonly messageId: string;
  readonly createdAt: number;
}

interface ConversationBucket {
  readonly ids: Set<string>;
  readonly entries: LiteralBucketEntry[];
  sorted: boolean;
}

const normalizeAccountId = (
  accountId: string | null | undefined,
  activeAccountId: string | null,
): string => {
  if (accountId !== undefined && accountId !== null && accountId !== "") {
    return accountId;
  }
  return activeAccountId ?? "";
};

const bucketKey = (accountId: string, conversationId: string): string =>
  `${accountId}\0${conversationId}`;

const addToBucket = (
  buckets: Map<string, ConversationBucket>,
  key: string,
  messageId: string,
  createdAt: number,
): void => {
  let bucket = buckets.get(key);
  if (bucket === undefined) {
    bucket = {
      ids: new Set<string>([messageId]),
      entries: [{ messageId, createdAt }],
      sorted: true,
    };
    buckets.set(key, bucket);
    return;
  }
  bucket.ids.add(messageId);
  const last = bucket.entries[bucket.entries.length - 1];
  if (bucket.sorted && last !== undefined && last.createdAt > createdAt) {
    bucket.sorted = false;
  }
  bucket.entries.push({ messageId, createdAt });
};

const lowerBound = (entries: readonly LiteralBucketEntry[], target: number): number => {
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const midEntry = entries[mid];
    if (midEntry !== undefined && midEntry.createdAt < target) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  return lo;
};

const matchBucket = (
  bucket: ConversationBucket | undefined,
  semantic: SemanticSearchHit,
  dualHitMessageIds: Set<string>,
): boolean => {
  if (bucket === undefined || bucket.entries.length === 0) return false;
  let matched = false;
  const ids = bucket.ids;

  const checkKey = (key: string): void => {
    if (key !== "" && ids.has(key)) {
      dualHitMessageIds.add(key);
      matched = true;
    }
  };

  checkKey(semantic.anchor_record_key);
  checkKey(semantic.anchor_message_range.start_record_key);
  checkKey(semantic.anchor_message_range.end_record_key);
  for (let index = 0; index < semantic.preview_messages.length; index += 1) {
    const preview = semantic.preview_messages[index];
    if (preview !== undefined) checkKey(preview.record_key);
  }

  if (semantic.start_created_at <= semantic.end_created_at) {
    if (!bucket.sorted) {
      bucket.entries.sort((left, right) => left.createdAt - right.createdAt);
      bucket.sorted = true;
    }
    const entries = bucket.entries;
    let index = lowerBound(entries, semantic.start_created_at);
    while (index < entries.length) {
      const entry = entries[index];
      if (entry === undefined || entry.createdAt > semantic.end_created_at) break;
      dualHitMessageIds.add(entry.messageId);
      matched = true;
      index += 1;
    }
  }

  return matched;
};

/**
 * Option C1 client-side deduplicating merge (< 0.5 ms).
 * Preserves literal hit order while marking overlapping literal hits with
 * `dualHitMessageIds` and filtering overlapping chunks out of `supplementHits`.
 */
export const mergeLiteralAndSemanticHits = (
  literalHits: readonly SearchHit[],
  semanticHits: readonly SemanticSearchHit[],
  activeAccountId: string | null,
): SemanticMergeResult => {
  if (semanticHits.length === 0) {
    return {
      dualHitMessageIds: new Set<string>(),
      supplementHits: [],
      overlapCount: 0,
      supplementCount: 0,
    };
  }

  const scopedBuckets = new Map<string, ConversationBucket>();
  const unscopedBuckets =
    activeAccountId === null ? new Map<string, ConversationBucket>() : null;

  for (let index = 0; index < literalHits.length; index += 1) {
    const literal = literalHits[index];
    if (literal === undefined) continue;
    if (unscopedBuckets !== null && literal.source_account_id === "") {
      addToBucket(
        unscopedBuckets,
        literal.conversation_id,
        literal.message_id,
        literal.created_at,
      );
    } else {
      const key = bucketKey(
        normalizeAccountId(literal.source_account_id, activeAccountId),
        literal.conversation_id,
      );
      addToBucket(scopedBuckets, key, literal.message_id, literal.created_at);
    }
  }

  const dualHitMessageIds = new Set<string>();
  const supplementHits: SemanticSearchHit[] = [];

  for (let index = 0; index < semanticHits.length; index += 1) {
    const semantic = semanticHits[index];
    if (semantic === undefined) continue;
    const key = bucketKey(
      normalizeAccountId(semantic.source_account_id, activeAccountId),
      semantic.conversation_id,
    );
    const scopedMatch = matchBucket(scopedBuckets.get(key), semantic, dualHitMessageIds);
    const unscopedMatch =
      unscopedBuckets !== null &&
      matchBucket(
        unscopedBuckets.get(semantic.conversation_id),
        semantic,
        dualHitMessageIds,
      );
    if (!scopedMatch && !unscopedMatch) {
      supplementHits.push(semantic);
    }
  }

  return {
    dualHitMessageIds,
    supplementHits,
    overlapCount: dualHitMessageIds.size,
    supplementCount: supplementHits.length,
  };
};

interface Interval {
  start: number;
  end: number;
}

const buildCodepointToUtf16 = (text: string): number[] => {
  const map: number[] = [];
  let utf16 = 0;
  for (const ch of text) {
    map.push(utf16);
    utf16 += ch.length;
  }
  map.push(utf16);
  return map;
};

const mergeOverlapIntervals = (
  hit: SemanticSearchHit,
  cpToUtf16: readonly number[],
): Interval[] => {
  const cpLength = cpToUtf16.length - 1;
  const textLength = cpToUtf16[cpLength] ?? 0;
  const valid = hit.matched_substrings
    .map((span) => ({
      start: Math.max(0, Math.min(cpLength, Math.trunc(span.start))),
      end: Math.max(0, Math.min(cpLength, Math.trunc(span.end))),
    }))
    .filter((span) => span.end - span.start >= 2)
    .sort((left, right) => left.start - right.start || left.end - right.end);

  const merged: Interval[] = [];
  for (const span of valid) {
    const previous = merged.at(-1);
    if (previous !== undefined && span.start <= previous.end) {
      previous.end = Math.max(previous.end, span.end);
    } else {
      merged.push({ ...span });
    }
  }
  return merged.map((span) => ({
    start: cpToUtf16[span.start] ?? 0,
    end: cpToUtf16[span.end] ?? textLength,
  }));
};

const locateCoreRange = (
  text: string,
  hit: SemanticSearchHit,
): { start: number; end: number } => {
  if (hit.core_text === "") return { start: 0, end: text.length };

  if (hit.preview_messages.length > 1) {
    let offset = 0;
    for (const pm of hit.preview_messages) {
      if (pm.is_core) {
        if (text.startsWith(hit.core_text, offset)) {
          return { start: offset, end: offset + hit.core_text.length };
        }
        break;
      }
      offset += pm.text.length + 1;
    }
  }

  const firstAt = text.indexOf(hit.core_text);
  if (firstAt < 0) return { start: 0, end: text.length };

  const lastAt = text.lastIndexOf(hit.core_text);
  const foundAt =
    lastAt > firstAt && (text.endsWith(hit.core_text) || firstAt === 0)
      ? lastAt
      : firstAt;
  return { start: foundAt, end: foundAt + hit.core_text.length };
};

/**
 * Splits a semantic snippet into 3 light-cue layers:
 * - `muted`: leading/trailing greeting context outside `core_text`
 * - `core`: core semantic sentence with subtle tint
 * - `overlap`: >= 2-char accidental query substring with light underline (no bold/mark)
 */
export const buildSemanticSnippetParts = (
  hit: SemanticSearchHit,
): readonly SemanticSnippetPart[] => {
  const text = hit.snippet;
  if (text === "") return [];

  const { start: coreStart, end: coreEnd } = locateCoreRange(text, hit);
  const cpToUtf16 = buildCodepointToUtf16(text);
  const overlaps = mergeOverlapIntervals(hit, cpToUtf16);
  const cuts = new Set<number>([0, coreStart, coreEnd, text.length]);
  for (const span of overlaps) {
    cuts.add(span.start);
    cuts.add(span.end);
  }
  const boundaries = [...cuts].sort((left, right) => left - right);

  const parts: SemanticSnippetPart[] = [];
  for (let index = 0; index < boundaries.length - 1; index += 1) {
    const start = boundaries[index];
    const end = boundaries[index + 1];
    if (start === undefined || end === undefined || end <= start) continue;

    const slice = text.slice(start, end);
    const inOverlap = overlaps.some((span) => start >= span.start && end <= span.end);
    const inCore = start >= coreStart && end <= coreEnd;
    const layer: SemanticSnippetPart["layer"] = inOverlap
      ? "overlap"
      : inCore
        ? "core"
        : "muted";

    const previous = parts.at(-1);
    if (previous !== undefined && previous.layer === layer) {
      parts[parts.length - 1] = { text: previous.text + slice, layer };
    } else {
      parts.push({ text: slice, layer });
    }
  }

  return parts;
};

export const withSemanticHydrationHits = (
  literalHits: readonly SearchHit[],
  supplementHits: readonly SemanticSearchHit[],
): readonly SearchHit[] => {
  if (supplementHits.length === 0) return literalHits;
  const existing = new Set(literalHits.map((item) => item.conversation_id));
  const extra: SearchHit[] = [];
  for (const item of supplementHits) {
    if (existing.has(item.conversation_id)) continue;
    existing.add(item.conversation_id);
    extra.push({
      message_id: item.anchor_record_key,
      conversation_id: item.conversation_id,
      source_account_id: item.source_account_id ?? "",
      sender_uid: "",
      sender_display_name: null,
      message_type: "text",
      has_attachment: false,
      created_at: item.start_created_at,
      snippet: item.snippet,
      attachment_file_name: null,
      is_self: false,
    });
  }
  return extra.length === 0 ? literalHits : [...literalHits, ...extra];
};

export const semanticAnchorMeta = (
  uiState: SemanticUiState,
  dualCount: number,
  supplementCount: number,
): { visible: boolean; interactive: boolean; text: string } => {
  if (uiState === "all_overlap" && dualCount > 0) {
    return {
      visible: true,
      interactive: false,
      text: `已合并 ${String(dualCount)} 条双命中`,
    };
  }
  if ((uiState === "ready" || uiState === "building") && supplementCount > 0) {
    return {
      visible: true,
      interactive: true,
      text:
        dualCount > 0
          ? `已合并 ${String(dualCount)} 条双命中 · 另有 ${String(supplementCount)} 段语义补充 · 查看 ↓`
          : `另有 ${String(supplementCount)} 段语义补充 · 查看 ↓`,
    };
  }
  return { visible: false, interactive: false, text: "" };
};
