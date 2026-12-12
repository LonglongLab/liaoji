import DOMPurify from "dompurify";

import type {
  AttachmentSummary,
  FavoriteAttachment,
  FavoriteCategory,
  FavoriteDetail,
  FavoriteListResponse,
  FavoriteSourceState,
} from "@/api/archiveApi";

export type SearchSourceScope = "all" | "messages" | "favorites";

export interface FavoriteCategoryOption {
  readonly id: FavoriteCategory | "all";
  readonly label: string;
}

export const FAVORITE_CATEGORIES: readonly FavoriteCategoryOption[] = [
  { id: "all", label: "全部" },
  { id: "note", label: "笔记" },
  { id: "article", label: "文章" },
  { id: "file", label: "文件" },
  { id: "record", label: "聊天记录" },
  { id: "media", label: "图片/视频" },
  { id: "voice", label: "语音" },
  { id: "text", label: "文本" },
  { id: "other", label: "其他" },
];

export interface FavoriteRecordEntry {
  readonly sender: string;
  readonly time: string;
  readonly kind: string;
  readonly text: string;
  readonly dataId: string | null;
}

export interface FavoriteLocationPayload {
  readonly poiname: string;
  readonly label: string;
  readonly lat: string;
  readonly lng: string;
}

export interface FavoriteMiniprogramPayload {
  readonly appName: string;
  readonly title: string;
  readonly pagePath: string;
}

export interface FavoriteFinderPayload {
  readonly kind: string;
  readonly title: string;
  readonly author: string;
  readonly desc: string;
  readonly feedCount: number | null;
}

export interface FavoriteTingPayload {
  readonly title: string;
  readonly author: string;
  readonly desc: string;
}

export interface FavoriteUnsupportedPayload {
  readonly favType: number | null;
  readonly legacyUnrefreshed: boolean;
}

export interface FavoriteProductPayload {
  readonly title: string;
  readonly desc: string;
}

export interface FavoriteLinkPayload {
  readonly title: string;
  readonly desc: string;
  readonly url: string;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const asString = (value: unknown): string => (typeof value === "string" ? value.trim() : "");

export const extractFavoriteRecords = (detail: FavoriteDetail): FavoriteRecordEntry[] => {
  const raw = detail.payload?.records;
  if (!Array.isArray(raw)) return [];
  const entries: FavoriteRecordEntry[] = [];
  for (const item of raw) {
    if (!isRecord(item)) continue;
    const sender = asString(item.sender) || "成员";
    const time = asString(item.time);
    const kind = asString(item.kind) || "text";
    const text = asString(item.text);
    const dataId = asString(item.data_id) || null;
    if (text === "" && dataId === null) continue;
    entries.push({ sender, time, kind, text, dataId });
  }
  return entries;
};

export const extractFavoriteLocation = (detail: FavoriteDetail): FavoriteLocationPayload | null => {
  const raw = detail.payload?.location;
  if (!isRecord(raw)) return null;
  const poiname = asString(raw.poiname);
  const label = asString(raw.label);
  const lat = asString(raw.lat);
  const lng = asString(raw.lng);
  if (poiname === "" && label === "" && lat === "" && lng === "") return null;
  return { poiname, label, lat, lng };
};

export const extractFavoriteMiniprogram = (
  detail: FavoriteDetail,
): FavoriteMiniprogramPayload | null => {
  const raw = detail.payload?.miniprogram;
  if (!isRecord(raw)) return null;
  const appName = asString(raw.app_name);
  const title = asString(raw.title);
  const pagePath = asString(raw.page_path);
  if (appName === "" && title === "" && pagePath === "") return null;
  return { appName, title, pagePath };
};

const asNonNegativeInt = (value: unknown): number | null => {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return value;
  return null;
};

export const finderKindLabel = (kind: string): string => {
  switch (kind) {
    case "collection":
      return "视频号合集";
    case "live":
      return "视频号直播";
    case "topic":
      return "视频号话题";
    case "column":
      return "视频号专栏";
    case "shop":
      return "视频号橱窗";
    case "namecard":
      return "视频号名片";
    default:
      return "视频号";
  }
};

export const extractFavoriteFinder = (detail: FavoriteDetail): FavoriteFinderPayload | null => {
  const raw = detail.payload?.finder;
  if (!isRecord(raw)) return null;
  const kind = asString(raw.kind) || "feed";
  const title = asString(raw.title);
  const author = asString(raw.author);
  const desc = asString(raw.desc);
  const feedCount = asNonNegativeInt(raw.feed_count);
  if (title === "" && author === "" && desc === "" && feedCount === null) return null;
  return { kind, title, author, desc, feedCount };
};

export const extractFavoriteTing = (detail: FavoriteDetail): FavoriteTingPayload | null => {
  const raw = detail.payload?.ting;
  if (!isRecord(raw)) return null;
  const title = asString(raw.title);
  const author = asString(raw.author);
  const desc = asString(raw.desc);
  if (title === "" && author === "" && desc === "") return null;
  return { title, author, desc };
};

export const extractFavoriteUnsupported = (
  detail: FavoriteDetail,
): FavoriteUnsupportedPayload | null => {
  const raw = detail.payload?.unsupported;
  if (isRecord(raw)) {
    return {
      favType: asNonNegativeInt(raw.fav_type) ?? detail.fav_type,
      legacyUnrefreshed: false,
    };
  }
  if (detail.payload === null && /^类型 \d+$/.test(detail.title.trim())) {
    return { favType: detail.fav_type, legacyUnrefreshed: true };
  }
  return null;
};

export const extractFavoriteProduct = (detail: FavoriteDetail): FavoriteProductPayload | null => {
  const raw = detail.payload?.product;
  if (!isRecord(raw)) return null;
  const title = asString(raw.title);
  const desc = asString(raw.desc);
  if (title === "" && desc === "") return null;
  return { title, desc };
};

export const extractFavoriteLink = (detail: FavoriteDetail): FavoriteLinkPayload | null => {
  const raw = detail.payload?.link;
  const urlFromPayload = isRecord(raw) ? asString(raw.url) : "";
  const url = urlFromPayload || (detail.source_url?.trim() ?? "");
  const title = (isRecord(raw) ? asString(raw.title) : "") || detail.title;
  const desc = (isRecord(raw) ? asString(raw.desc) : "") || detail.summary;
  if (url === "" && !isRecord(raw)) return null;
  return { title, desc, url };
};

export const formatFavoriteHost = (url: string | null): string | null => {
  if (url === null || url.trim() === "") return null;
  try {
    return new URL(url).host;
  } catch {
    return null;
  }
};

export const isSafeExternalUrl = (url: string | null): url is string => {
  if (url === null || url.trim() === "") return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
};

export const toFavoriteAttachmentSummary = (
  favoriteId: string,
  att: FavoriteAttachment,
): AttachmentSummary => ({
  id: att.id,
  message_id: favoriteId,
  kind:
    att.kind === "voice"
      ? "audio"
      : att.kind === "image" || att.kind === "emoji" || att.kind === "video" || att.kind === "file"
        ? att.kind
        : "unknown",
  file_name: att.file_name,
  mime_type: att.mime_type,
  size: att.size,
  duration_ms: att.duration_ms,
  cache_status:
    att.cache_status === "ready"
      ? "ready"
      : att.cache_status === "uncached"
        ? "source_missing"
        : "failed",
  failure_code: null,
  attempt_count: 1,
  content_available: att.cache_status === "ready",
  variant: att.cache_status === "ready" ? "original" : null,
});

const FAVORITE_HTML_ALLOWED_TAGS = [
  "body",
  "p",
  "br",
  "div",
  "span",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "ul",
  "ol",
  "li",
  "blockquote",
  "pre",
  "code",
  "strong",
  "b",
  "em",
  "i",
  "u",
  "s",
  "del",
  "hr",
  "a",
  "img",
  "table",
  "thead",
  "tbody",
  "tr",
  "th",
  "td",
  "figure",
  "figcaption",
];

const FAVORITE_HTML_ALLOWED_ATTR = ["href", "src", "alt", "title", "colspan", "rowspan", "rel", "target"];
const FAVORITE_HTML_FORBID_TAGS = ["script", "style", "iframe", "object", "embed", "svg", "math"];
const FAVORITE_HTML_FORBID_ATTR = ["srcset", "style", "id", "class", "name", "formaction"];

/**
 * 二次清洗（defense-in-depth）：
 * - 后端已做严格白名单清洗，前端再经 DOMPurify 过滤并剥离所有外链图片；
 * - 笔记内部 `/api/v1/favorites/...` 图片先转成 `data-fav-src`（避免 `--api-token` 打包模式发出未鉴权 `<img>` 请求），
 *   由详情面板挂载后经 `api.getFavoriteAttachment` 拉取为 `blob:` URL 渲染。
 */
export const sanitizeFavoriteHtml = (rawHtml: string | null): string => {
  if (rawHtml === null || rawHtml.trim() === "") return "";
  const cleaned = DOMPurify.sanitize(rawHtml, {
    ALLOWED_TAGS: FAVORITE_HTML_ALLOWED_TAGS,
    ALLOWED_ATTR: FAVORITE_HTML_ALLOWED_ATTR,
    FORBID_TAGS: FAVORITE_HTML_FORBID_TAGS,
    FORBID_CONTENTS: FAVORITE_HTML_FORBID_TAGS,
    FORBID_ATTR: FAVORITE_HTML_FORBID_ATTR,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    SANITIZE_DOM: true,
  });
  if (typeof globalThis.DOMParser !== "function") return cleaned;
  const doc = new globalThis.DOMParser().parseFromString(cleaned, "text/html");
  for (const link of doc.body.querySelectorAll("a")) {
    const href = link.getAttribute("href") ?? "";
    if (!isSafeExternalUrl(href)) {
      link.removeAttribute("href");
      continue;
    }
    link.setAttribute("target", "_blank");
    link.setAttribute("rel", "noopener noreferrer");
  }
  for (const img of doc.body.querySelectorAll("img")) {
    const src = (img.getAttribute("src") ?? "").trim();
    if (src.startsWith("/api/v1/favorites/")) {
      img.setAttribute("data-fav-src", src);
      img.removeAttribute("src");
      img.setAttribute("loading", "lazy");
    } else {
      img.remove();
    }
  }
  return doc.body.innerHTML;
};

export interface FavoriteSourceNotice {
  readonly tone: "info" | "amber" | "danger";
  readonly title: string;
  readonly body: string;
  readonly reportable: boolean;
}

export const EMPTY_FAVORITE_LIST_PAGE: FavoriteListResponse = {
  source_state: "uninitialized",
  total_count: 0,
  last_synced_at: null,
  last_error_code: null,
  category_counts: {},
  tag_counts: {},
  items: [],
  next_cursor: null,
  has_more: false,
};

export interface FavoriteStructuredCard {
  readonly kicker: string;
  readonly title: string;
  readonly body: string;
}

export const buildFavoriteStructuredCard = (detail: FavoriteDetail): FavoriteStructuredCard | null => {
  const loc = extractFavoriteLocation(detail);
  if (loc !== null) {
    const coords = loc.lat !== "" && loc.lng !== "" ? `（${loc.lat}, ${loc.lng}）` : "";
    return { kicker: "位置", title: loc.poiname || detail.title, body: `${loc.label}${coords}`.trim() };
  }
  const mp = extractFavoriteMiniprogram(detail);
  if (mp !== null) {
    return {
      kicker: mp.appName !== "" ? `小程序 · ${mp.appName}` : "小程序",
      title: mp.title || detail.title,
      body: mp.pagePath !== "" ? `路径：${mp.pagePath}` : detail.summary,
    };
  }
  const ting = extractFavoriteTing(detail);
  if (ting !== null) {
    return {
      kicker: ting.author !== "" ? `${detail.type_label} · ${ting.author}` : detail.type_label,
      title: ting.title || detail.title,
      body: ting.desc,
    };
  }
  const product = extractFavoriteProduct(detail);
  if (product !== null) {
    return { kicker: "商品卡片", title: product.title || detail.title, body: product.desc };
  }
  return null;
};

export const extractFavoriteAttachmentId = (src: string): string | null => {
  const match = /\/attachments\/([^/?#"']+)/.exec(src);
  if (!match?.[1]) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
};

export const favoriteListEmptyCopy = (options: {
  uncachedOnly: boolean;
  filtered: boolean;
  isRemote: boolean;
}): { title: string; subtitle: string } => {
  if (options.uncachedOnly) {
    return {
      title: "没有匹配的收藏",
      subtitle: "当前筛选下所有收藏原件均已就绪，可关闭「仅看未缓存」查看全部。",
    };
  }
  if (options.filtered) {
    return { title: "没有匹配的收藏", subtitle: "换个关键词或切回「全部」分类试试。" };
  }
  return {
    title: "还没有已同步的微信收藏",
    subtitle: options.isRemote
      ? "请先在本机桌面端完成同步，远程收藏即会自动呈现。"
      : "点右上角「刷新」即可从电脑微信同步最新收藏。",
  };
};

export const favoriteSourceNotice = (
  state: FavoriteSourceState,
  lastErrorCode: string | null,
  mode: "local" | "remote" = "local",
): FavoriteSourceNotice | null => {
  if (mode === "remote") return null;
  if (state === "uninitialized") {
    return {
      tone: "info",
      title: "尚未检测到微信收藏库",
      body: "请先在电脑微信左侧打开一次「收藏」，让微信在本地建立收藏缓存，再点击右上角「刷新」或总览页「更新档案」。",
      reportable: false,
    };
  }
  if (state === "locked") {
    return {
      tone: "amber",
      title: "微信收藏数据库正被占用或暂不可读",
      body: "如果正在微信中编辑或同步收藏，请稍候片刻再点击「刷新」，已有归档副本不会丢失。",
      reportable: lastErrorCode !== null,
    };
  }
  if (state === "error") {
    return {
      tone: "danger",
      title: "读取微信收藏遇到异常",
      body: "聊册已保留此前同步的收藏内容。请确认已导入最新微信密钥，或稍后重试刷新。",
      reportable: true,
    };
  }
  return null;
};
