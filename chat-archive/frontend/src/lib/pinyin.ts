/**
 * Shared frontend directory name matching & pinyin span engine (PSU-2.290).
 *
 * Keeps 1-to-1 matching semantics with backend `chat_archive/directory_match.py`
 * and shares the same MIT `mozillazg/pinyin-data` generated table (`pinyinData.ts`).
 */

import { charPinyin } from "@/lib/pinyinData";
import { buildNormalizedIndex, codePointLength, normalizeForMatch } from "@/lib/textNormalize";

export const MAX_FUZZY_QUERY_LENGTH = 16;
export const MAX_PINYIN_QUERY_LENGTH = 32;

const DIGRAPH_INITIALS = new Set(["zh", "ch", "sh"]);

const asciiLetterMask = (value: string): number => {
  let mask = 0;
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code >= 97 && code <= 122) mask |= 1 << (code - 97);
  }
  return mask;
};

const readingsLetterMask = (readings: readonly string[]): number => {
  let mask = 0;
  for (const syllable of readings) mask |= asciiLetterMask(syllable);
  return mask;
};

interface IndexedUnit {
  char: string;
  origStart: number;
  origEnd: number;
  readings: readonly string[];
}

interface CompiledPinyinText {
  units: readonly IndexedUnit[];
  letterMask: number;
  hasHanzi: boolean;
}

const buildPinyinUnits = (text: string): CompiledPinyinText => {
  const { normalized, starts, ends } = buildNormalizedIndex(text);
  const units: IndexedUnit[] = [];
  let letterMask = 0;
  let hasHanzi = false;

  let pos = 0;
  while (pos < normalized.length) {
    const cp = normalized.codePointAt(pos);
    const step = cp !== undefined && cp > 0xffff ? 2 : 1;
    const ch = normalized.slice(pos, pos + step);
    const origStart = starts[pos] ?? 0;
    const origEnd = ends[pos + step - 1] ?? text.length;
    const py = step === 1 && (cp ?? 0) >= 0x3000 ? charPinyin(ch) : [];
    if (py.length > 0) {
      hasHanzi = true;
      letterMask |= readingsLetterMask(py);
    } else {
      letterMask |= asciiLetterMask(ch);
    }
    units.push({ char: ch, origStart, origEnd, readings: py });
    pos += step;
  }

  return { units, letterMask, hasHanzi };
};

const isWhitespace = (ch: string): boolean => ch.trim() === "";

const isSubsequence = (text: string, needle: string): boolean => {
  let pos = 0;
  for (const ch of needle) {
    const found = text.indexOf(ch, pos);
    if (found < 0) return false;
    pos = found + ch.length;
  }
  return true;
};

const matchHanziUnit = (
  readings: readonly string[],
  compact: string,
  ci: number,
  qi: number,
  recurse: (nextCi: number, nextQi: number) => number,
): number => {
  for (const syllable of readings) {
    if (compact.startsWith(syllable, qi)) {
      const hit = recurse(ci + 1, qi + syllable.length);
      if (hit >= 0) return hit;
    }
  }
  const qCh = compact.charAt(qi);
  if (readings.some((syllable) => syllable.charAt(0) === qCh)) {
    const hit = recurse(ci + 1, qi + 1);
    if (hit >= 0) return hit;
  }
  if (qi + 1 < compact.length) {
    const qTwo = compact.slice(qi, qi + 2);
    if (DIGRAPH_INITIALS.has(qTwo) && readings.some((syllable) => syllable.startsWith(qTwo))) {
      const hit = recurse(ci + 1, qi + 2);
      if (hit >= 0) return hit;
    }
  }
  const rem = compact.slice(qi);
  return readings.some((syllable) => syllable.startsWith(rem)) ? ci + 1 : -1;
};

const matchCompiledPinyin = (
  compiled: CompiledPinyinText,
  compact: string,
  qMask: number,
): [number, number] | null => {
  if (
    !compiled.hasHanzi ||
    qMask === 0 ||
    compact.length === 0 ||
    codePointLength(compact) > MAX_PINYIN_QUERY_LENGTH ||
    (compiled.letterMask & qMask) !== qMask
  ) {
    return null;
  }

  const { units } = compiled;
  const nLen = units.length;
  const qLen = compact.length;
  const memo = new Map<number, number>();

  const dfs = (ci: number, qi: number): number => {
    if (qi === qLen) return ci;
    if (ci >= nLen) return -1;
    const key = ci * (qLen + 1) + qi;
    const cached = memo.get(key);
    if (cached !== undefined) return cached;

    const unit = units[ci];
    if (unit === undefined) return -1;
    if (isWhitespace(unit.char)) {
      const res = dfs(ci + 1, qi);
      memo.set(key, res);
      return res;
    }
    if (compact.startsWith(unit.char, qi)) {
      const hit = dfs(ci + 1, qi + unit.char.length);
      if (hit >= 0) {
        memo.set(key, hit);
        return hit;
      }
    }
    const res =
      unit.readings.length > 0 ? matchHanziUnit(unit.readings, compact, ci, qi, dfs) : -1;
    memo.set(key, res);
    return res;
  };

  for (let start = 0; start < nLen; start += 1) {
    const startUnit = units[start];
    if (startUnit === undefined || isWhitespace(startUnit.char)) continue;
    const endIdx = dfs(start, 0);
    if (endIdx > start) {
      const lastUnit = units[endIdx - 1];
      if (lastUnit !== undefined) return [startUnit.origStart, lastUnit.origEnd];
    }
  }
  return null;
};

/**
 * Return original UTF-16 ``[start, end]`` offsets when ``text`` matches ``query`` via pinyin.
 */
export const matchPinyinSpan = (
  text: string | null | undefined,
  query: string | null | undefined,
): [number, number] | null => {
  if (!text || !query) return null;
  const rawNorm = normalizeForMatch(query).trim();
  if (rawNorm === "") return null;
  const compact = rawNorm.replace(/\s+/g, "");
  const qMask = asciiLetterMask(compact);
  if (qMask === 0 || codePointLength(compact) > MAX_PINYIN_QUERY_LENGTH) return null;
  return matchCompiledPinyin(buildPinyinUnits(text), compact, qMask);
};

/**
 * Shared directory filter predicate (literal substring, contiguous pinyin, or literal subsequence).
 *
 * Uses whole-string NFKC + full casefold normalization and checks literal match
 * before touching the pinyin lookup table, so pure non-ASCII queries never decode pinyin data.
 */
export const matchesDirectoryQuery = (
  text: string | null | undefined,
  query: string | null | undefined,
  options?: { allowFuzzy?: boolean },
): boolean => {
  const rawNorm = normalizeForMatch(query ?? "").trim();
  if (rawNorm === "") return true;
  if (!text) return false;

  const normText = normalizeForMatch(text);
  if (normText.includes(rawNorm)) return true;

  const compact = rawNorm.replace(/\s+/g, "");
  const qMask = asciiLetterMask(compact);
  if (qMask !== 0 && codePointLength(compact) <= MAX_PINYIN_QUERY_LENGTH) {
    if (matchCompiledPinyin(buildPinyinUnits(text), compact, qMask) !== null) return true;
  }

  const allowFuzzy = options?.allowFuzzy ?? true;
  if (
    allowFuzzy &&
    codePointLength(rawNorm) <= MAX_FUZZY_QUERY_LENGTH &&
    isSubsequence(normText, rawNorm)
  ) {
    return true;
  }
  return false;
};

export const matchesDirectoryFields = (
  fields: readonly (string | null | undefined)[],
  query: string | null | undefined,
  options?: { allowFuzzy?: boolean },
): boolean => {
  if (normalizeForMatch(query ?? "").trim() === "") return true;
  return fields.some((field) => matchesDirectoryQuery(field, query, options));
};
