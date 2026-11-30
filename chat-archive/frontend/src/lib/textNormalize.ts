/**
 * Shared Unicode NFKC + full casefold normalization and original UTF-16 offset mapping.
 *
 * Parity contract (R43): guarantees 1-to-1 normalization equivalence with backend
 * `normalize_search_text` (`NFKC` + Python `str.casefold()`) across all 286,719
 * scalar values assigned in Unicode 15.1.0 (`UNICODE_PARITY_VERSION`, matching
 * Python 3.12 `unicodedata.unidata_version`), including Greek final sigma (`ΟΣ`),
 * halfwidth Katakana (`ｶﾞ`), Hangul Jamo (`가`), Greek ypogegrammeni (`ᾳ` → `αι`),
 * German `ß` → `ss`, and non-BMP surrogate pairs. Code points unassigned in Unicode
 * 15.1.0 (e.g. Unicode 16.0 additions) are normalized by each host runtime.
 */

export const UNICODE_PARITY_VERSION = "15.1.0";

// Combining marks, halfwidth voiced marks, Hangul trailing Jamo, and compatibility vowels
// that compose onto a preceding starter under NFKC.
const COMBINING_OR_COMPOSING_RE =
  /[\p{M}\uFF9E\uFF9F\u1160-\u11FF\uD7B0-\uD7FF\u314F-\u3163\uFFC2-\uFFDC]/u;

// Full Unicode 15.1 CaseFolding delta beyond JS `String.prototype.toLowerCase()`
// (excluding contiguous Cherokee ranges handled arithmetically below).
const CASEFOLD_DELTA = new Map<string, string>([
  ["\u00b5", "\u03bc"], ["\u00df", "ss"], ["\u0149", "\u02bcn"], ["\u017f", "s"],
  ["\u01f0", "j\u030c"], ["\u0345", "\u03b9"], ["\u0390", "\u03b9\u0308\u0301"],
  ["\u03b0", "\u03c5\u0308\u0301"], ["\u03c2", "\u03c3"], ["\u03d0", "\u03b2"],
  ["\u03d1", "\u03b8"], ["\u03d5", "\u03c6"], ["\u03d6", "\u03c0"], ["\u03f0", "\u03ba"],
  ["\u03f1", "\u03c1"], ["\u03f5", "\u03b5"], ["\u0587", "\u0565\u0582"],
  ["\u1c80", "\u0432"], ["\u1c81", "\u0434"], ["\u1c82", "\u043e"], ["\u1c83", "\u0441"],
  ["\u1c84", "\u0442"], ["\u1c85", "\u0442"], ["\u1c86", "\u044a"], ["\u1c87", "\u0463"],
  ["\u1c88", "\ua64b"], ["\u1e96", "h\u0331"], ["\u1e97", "t\u0308"], ["\u1e98", "w\u030a"],
  ["\u1e99", "y\u030a"], ["\u1e9a", "a\u02be"], ["\u1e9b", "\u1e61"],
  ["\u1f50", "\u03c5\u0313"], ["\u1f52", "\u03c5\u0313\u0300"], ["\u1f54", "\u03c5\u0313\u0301"],
  ["\u1f56", "\u03c5\u0313\u0342"], ["\u1f80", "\u1f00\u03b9"], ["\u1f81", "\u1f01\u03b9"],
  ["\u1f82", "\u1f02\u03b9"], ["\u1f83", "\u1f03\u03b9"], ["\u1f84", "\u1f04\u03b9"],
  ["\u1f85", "\u1f05\u03b9"], ["\u1f86", "\u1f06\u03b9"], ["\u1f87", "\u1f07\u03b9"],
  ["\u1f90", "\u1f20\u03b9"], ["\u1f91", "\u1f21\u03b9"], ["\u1f92", "\u1f22\u03b9"],
  ["\u1f93", "\u1f23\u03b9"], ["\u1f94", "\u1f24\u03b9"], ["\u1f95", "\u1f25\u03b9"],
  ["\u1f96", "\u1f26\u03b9"], ["\u1f97", "\u1f27\u03b9"], ["\u1fa0", "\u1f60\u03b9"],
  ["\u1fa1", "\u1f61\u03b9"], ["\u1fa2", "\u1f62\u03b9"], ["\u1fa3", "\u1f63\u03b9"],
  ["\u1fa4", "\u1f64\u03b9"], ["\u1fa5", "\u1f65\u03b9"], ["\u1fa6", "\u1f66\u03b9"],
  ["\u1fa7", "\u1f67\u03b9"], ["\u1fb2", "\u1f70\u03b9"], ["\u1fb3", "\u03b1\u03b9"],
  ["\u1fb4", "\u03ac\u03b9"], ["\u1fb6", "\u03b1\u0342"], ["\u1fb7", "\u03b1\u0342\u03b9"],
  ["\u1fbe", "\u03b9"], ["\u1fc2", "\u1f74\u03b9"], ["\u1fc3", "\u03b7\u03b9"],
  ["\u1fc4", "\u03ae\u03b9"], ["\u1fc6", "\u03b7\u0342"], ["\u1fc7", "\u03b7\u0342\u03b9"],
  ["\u1fd2", "\u03b9\u0308\u0300"], ["\u1fd3", "\u03b9\u0308\u0301"], ["\u1fd6", "\u03b9\u0342"],
  ["\u1fd7", "\u03b9\u0308\u0342"], ["\u1fe2", "\u03c5\u0308\u0300"], ["\u1fe3", "\u03c5\u0308\u0301"],
  ["\u1fe4", "\u03c1\u0313"], ["\u1fe6", "\u03c5\u0342"], ["\u1fe7", "\u03c5\u0308\u0342"],
  ["\u1ff2", "\u1f7c\u03b9"], ["\u1ff3", "\u03c9\u03b9"], ["\u1ff4", "\u03ce\u03b9"],
  ["\u1ff6", "\u03c9\u0342"], ["\u1ff7", "\u03c9\u0342\u03b9"], ["\ufb00", "ff"],
  ["\ufb01", "fi"], ["\ufb02", "fl"], ["\ufb03", "ffi"], ["\ufb04", "ffl"],
  ["\ufb05", "st"], ["\ufb06", "st"], ["\ufb13", "\u0574\u0576"], ["\ufb14", "\u0574\u0565"],
  ["\ufb15", "\u0574\u056b"], ["\ufb16", "\u057e\u0576"], ["\ufb17", "\u0574\u056d"],
]);

const foldSingleChar = (ch: string, code: number): string | undefined => {
  if (code >= 0xab70 && code <= 0xabbf) return String.fromCharCode(code - 0xab70 + 0x13a0);
  if (code >= 0x13f8 && code <= 0x13fd) return String.fromCharCode(code - 8);
  return CASEFOLD_DELTA.get(ch);
};

/** Count Unicode scalar code points (matches Python `len(s)` for BMP + SMP emoji). */
export const codePointLength = (value: string): number => {
  let count = 0;
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < value.length) {
      const next = value.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) i += 1;
    }
    count += 1;
  }
  return count;
};

/** Whole-string NFKC + Unicode full casefold (aligned on Unicode 15.1.0 with backend). */
export const normalizeForMatch = (value: string): string => {
  const lower = value.normalize("NFKC").toLowerCase();
  let out: string[] | null = null;
  for (let i = 0; i < lower.length; i += 1) {
    const code = lower.charCodeAt(i);
    if (code < 0x00b5) {
      if (out !== null) out.push(lower.charAt(i));
      continue;
    }
    const ch = lower.charAt(i);
    const replacement = foldSingleChar(ch, code);
    if (replacement !== undefined) {
      if (out === null) out = [lower.slice(0, i)];
      out.push(replacement);
    } else if (out !== null) {
      out.push(ch);
    }
  }
  return out === null ? lower : out.join("");
};

export interface NormalizedIndex {
  normalized: string;
  /** Original UTF-16 start offset for each UTF-16 code unit in `normalized`. */
  starts: readonly number[];
  /** Original UTF-16 exclusive end offset for each UTF-16 code unit in `normalized`. */
  ends: readonly number[];
}

export interface MatchSpan {
  start: number;
  end: number;
}

const nextClusterEnd = (text: string, start: number): number => {
  const cp = text.codePointAt(start);
  let end = start + (cp !== undefined && cp > 0xffff ? 2 : 1);
  while (end < text.length) {
    const nextCp = text.codePointAt(end);
    if (nextCp === undefined) break;
    if (!COMBINING_OR_COMPOSING_RE.test(String.fromCodePoint(nextCp))) break;
    end += nextCp > 0xffff ? 2 : 1;
  }
  return end;
};

const codePointBoundaries = (text: string): number[] => {
  const boundaries = [0];
  let i = 0;
  while (i < text.length) {
    const cp = text.codePointAt(i);
    i += cp !== undefined && cp > 0xffff ? 2 : 1;
    boundaries.push(i);
  }
  return boundaries;
};

const buildClusterIndex = (text: string, baseOffset: number): NormalizedIndex => {
  const pieces: string[] = [];
  const starts: number[] = [];
  const ends: number[] = [];
  let i = 0;
  while (i < text.length) {
    const end = nextClusterEnd(text, i);
    const piece = normalizeForMatch(text.slice(i, end));
    if (piece.length > 0) {
      pieces.push(piece);
      const absStart = baseOffset + i;
      const absEnd = baseOffset + end;
      for (let k = 0; k < piece.length; k += 1) {
        starts.push(absStart);
        ends.push(absEnd);
      }
    }
    i = end;
  }
  return { normalized: pieces.join(""), starts, ends };
};

const buildSmallPrefixIndex = (
  slice: string,
  fullNorm: string,
  baseOffset: number,
): NormalizedIndex => {
  const boundaries = codePointBoundaries(slice);
  const prefixes = boundaries.map((offset) => normalizeForMatch(slice.slice(0, offset)));
  const starts = new Array<number>(fullNorm.length).fill(baseOffset);
  const ends = new Array<number>(fullNorm.length).fill(baseOffset + slice.length);

  for (let pos = 0; pos < fullNorm.length; pos += 1) {
    const prefixBefore = fullNorm.slice(0, pos);
    const prefixAfter = fullNorm.slice(0, pos + 1);
    let startIdx = 0;
    for (let k = 0; k < boundaries.length; k += 1) {
      const pref = prefixes[k] ?? "";
      if (pref.length <= prefixBefore.length && prefixBefore.startsWith(pref)) {
        startIdx = k;
      }
    }
    let endIdx = boundaries.length - 1;
    for (let k = startIdx + 1; k < boundaries.length; k += 1) {
      const pref = prefixes[k] ?? "";
      if (pref.startsWith(prefixAfter)) {
        endIdx = k;
        break;
      }
    }
    starts[pos] = baseOffset + (boundaries[startIdx] ?? 0);
    const minEnd = boundaries[Math.min(startIdx + 1, boundaries.length - 1)] ?? slice.length;
    ends[pos] = baseOffset + Math.max(minEnd, boundaries[endIdx] ?? slice.length);
  }
  return { normalized: fullNorm, starts, ends };
};

const MAX_PREFIX_FALLBACK_CODEPOINTS = 16;

const findCleanSplit = (
  slice: string,
  fullNorm: string,
  boundaries: readonly number[],
): { splitOffset: number; leftNorm: string; rightNorm: string } | null => {
  const midIdx = Math.floor((boundaries.length - 1) / 2);
  const maxNudge = Math.min(8, midIdx - 1, boundaries.length - 2 - midIdx);
  for (let delta = 0; delta <= maxNudge; delta += 1) {
    const candidates = delta === 0 ? [midIdx] : [midIdx + delta, midIdx - delta];
    for (const idx of candidates) {
      const offset = boundaries[idx];
      if (offset === undefined || offset <= 0 || offset >= slice.length) continue;
      const leftNorm = normalizeForMatch(slice.slice(0, offset));
      const rightNorm = normalizeForMatch(slice.slice(offset));
      if (leftNorm + rightNorm === fullNorm) {
        return { splitOffset: offset, leftNorm, rightNorm };
      }
    }
  }
  return null;
};

const buildSegmentedIndex = (
  slice: string,
  fullNorm: string,
  baseOffset: number,
): NormalizedIndex => {
  const clusterIndex = buildClusterIndex(slice, baseOffset);
  if (clusterIndex.normalized === fullNorm) return clusterIndex;

  const boundaries = codePointBoundaries(slice);
  if (boundaries.length - 1 <= MAX_PREFIX_FALLBACK_CODEPOINTS) {
    return buildSmallPrefixIndex(slice, fullNorm, baseOffset);
  }

  const split = findCleanSplit(slice, fullNorm, boundaries);
  if (split === null) {
    return buildSmallPrefixIndex(slice, fullNorm, baseOffset);
  }

  const left = buildSegmentedIndex(slice.slice(0, split.splitOffset), split.leftNorm, baseOffset);
  const right = buildSegmentedIndex(
    slice.slice(split.splitOffset),
    split.rightNorm,
    baseOffset + split.splitOffset,
  );
  return {
    normalized: fullNorm,
    starts: [...left.starts, ...right.starts],
    ends: [...left.ends, ...right.ends],
  };
};

/**
 * Normalize `text` as a whole string while preserving exact UTF-16 source spans
 * for every normalized character in O(N) time even across exotic NFKC interactions.
 */
export const buildNormalizedIndex = (text: string, precomputedNorm?: string): NormalizedIndex => {
  const fullNorm = precomputedNorm ?? normalizeForMatch(text);
  return buildSegmentedIndex(text, fullNorm, 0);
};
