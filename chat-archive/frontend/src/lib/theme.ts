/**
 * 全站主题注册表、偏好解析与 DOM 应用（PSU-2.300）。
 *
 * 唯一真源：主题 ID、明暗属性、theme-color 均集中在此，与 `public/theme-init.js`
 * 和 `src/styles/themes.css` 一一对应。所有浏览器全局对象（localStorage、document、
 * matchMedia）都收口在这里，`.vue` 组件不直接碰全局存储。
 */

import { postNativeWindowMessage } from "./nativeWindowState";

export type LightThemeId = "xuan-paper" | "clean-im" | "swiss-mono" | "linen-book";
export type DarkThemeId = "obsidian-night";
export type ThemeId = LightThemeId | DarkThemeId;
export type ColorScheme = "light" | "dark";

export interface ThemePreviewPalette {
  readonly canvas: string;
  readonly head: string;
  readonly otherBg: string;
  readonly otherInk: string;
  readonly selfBg: string;
  readonly selfInk: string;
  readonly accent: string;
  readonly rule: string;
  readonly tail: boolean;
  readonly serif: boolean;
}

export interface ThemeDefinition {
  readonly id: ThemeId;
  readonly name: string;
  readonly tagline: string;
  readonly scheme: ColorScheme;
  readonly themeColor: string;
  readonly swatches: readonly [string, string, string];
  readonly preview: ThemePreviewPalette;
}

export interface ThemePreference {
  readonly theme: ThemeId;
  readonly followSystem: boolean;
  readonly lightTheme: LightThemeId;
}

export const DEFAULT_THEME_ID: LightThemeId = "xuan-paper";
export const DARK_THEME_ID: DarkThemeId = "obsidian-night";
export const THEME_STORAGE_KEY = "liaoji:theme-preference";

export const THEME_DEFINITIONS: readonly [ThemeDefinition, ...ThemeDefinition[]] = [
  {
    id: "xuan-paper",
    name: "素宣净白",
    tagline: "微暖宣纸 · 衬线 · 克制森绿",
    scheme: "light",
    themeColor: "#f7f6f3",
    swatches: ["#f1f0eb", "#e3f1e8", "#147a3d"],
    preview: {
      canvas: "#f1f0eb",
      head: "#fbfbfa",
      otherBg: "#ffffff",
      otherInk: "#18181b",
      selfBg: "#e3f1e8",
      selfInk: "#13251a",
      accent: "#147a3d",
      rule: "#dfdcd3",
      tail: false,
      serif: true,
    },
  },
  {
    id: "clean-im",
    name: "极简清透",
    tagline: "冷浅灰 · 无衬线 · 冰川蓝灰",
    scheme: "light",
    themeColor: "#f4f6f9",
    swatches: ["#f2f4f7", "#e2ecf9", "#0b7d43"],
    preview: {
      canvas: "#f2f4f7",
      head: "#ffffff",
      otherBg: "#ffffff",
      otherInk: "#111827",
      selfBg: "#e2ecf9",
      selfInk: "#0f1f38",
      accent: "#0b7d43",
      rule: "#dde2e9",
      tail: true,
      serif: false,
    },
  },
  {
    id: "swiss-mono",
    name: "瑞士档案",
    tagline: "黑白石墨 · 细线 · 紧凑克制",
    scheme: "light",
    themeColor: "#f4f4f5",
    swatches: ["#f4f4f5", "#1f2937", "#18181b"],
    preview: {
      canvas: "#f4f4f5",
      head: "#ffffff",
      otherBg: "#ffffff",
      otherInk: "#18181b",
      selfBg: "#1f2937",
      selfInk: "#ffffff",
      accent: "#1f2937",
      rule: "#dcdce0",
      tail: false,
      serif: false,
    },
  },
  {
    id: "linen-book",
    name: "书页亚麻",
    tagline: "暖纸燕麦 · 衬线 · 去绿护眼",
    scheme: "light",
    themeColor: "#f6f3ed",
    swatches: ["#f2efe9", "#e7e0d4", "#754c28"],
    preview: {
      canvas: "#f2efe9",
      head: "#fcfbf9",
      otherBg: "#ffffff",
      otherInk: "#221f1b",
      selfBg: "#e7e0d4",
      selfInk: "#1f1d1a",
      accent: "#754c28",
      rule: "#dfd9ce",
      tail: false,
      serif: true,
    },
  },
  {
    id: "obsidian-night",
    name: "曜墨深宵",
    tagline: "深炭灰 · 低眩光 · 深松青",
    scheme: "dark",
    themeColor: "#171a21",
    swatches: ["#111317", "#17382a", "#1b7f48"],
    preview: {
      canvas: "#111317",
      head: "#171a21",
      otherBg: "#1e222b",
      otherInk: "#e6e9ef",
      selfBg: "#17382a",
      selfInk: "#e5f6ec",
      accent: "#1b7f48",
      rule: "#2a303c",
      tail: false,
      serif: false,
    },
  },
] as const;

const THEME_BY_ID = new Map<ThemeId, ThemeDefinition>(
  THEME_DEFINITIONS.map((definition) => [definition.id, definition]),
);

const LIGHT_THEME_IDS = new Set<string>(
  THEME_DEFINITIONS.filter((definition) => definition.scheme === "light").map(
    (definition) => definition.id,
  ),
);

export const isThemeId = (value: unknown): value is ThemeId =>
  typeof value === "string" && THEME_BY_ID.has(value as ThemeId);

export const isLightThemeId = (value: unknown): value is LightThemeId =>
  typeof value === "string" && LIGHT_THEME_IDS.has(value);

export const getThemeDefinition = (id: ThemeId): ThemeDefinition =>
  THEME_BY_ID.get(id) ?? THEME_DEFINITIONS[0];

export const DEFAULT_THEME_PREFERENCE: ThemePreference = {
  theme: DEFAULT_THEME_ID,
  followSystem: false,
  lightTheme: DEFAULT_THEME_ID,
};

export const normalizeThemePreference = (raw: unknown): ThemePreference => {
  if (typeof raw !== "object" || raw === null) return DEFAULT_THEME_PREFERENCE;
  const candidate = raw as Record<string, unknown>;
  const theme: ThemeId = isThemeId(candidate.theme) ? candidate.theme : DEFAULT_THEME_ID;
  const lightTheme: LightThemeId = isLightThemeId(candidate.lightTheme)
    ? candidate.lightTheme
    : isLightThemeId(theme)
      ? theme
      : DEFAULT_THEME_ID;
  const followSystem = candidate.followSystem === true;
  return { theme, followSystem, lightTheme };
};

export const resolveThemeId = (preference: ThemePreference, prefersDark: boolean): ThemeId => {
  if (preference.followSystem) {
    return prefersDark ? DARK_THEME_ID : preference.lightTheme;
  }
  return preference.theme;
};

export const isPublicSharePath = (pathname?: string): boolean => {
  const path = pathname ?? globalThis.location.pathname;
  return /^\/s(\/|$)/i.test(path);
};

export const readThemePreference = (storage?: Storage | null): ThemePreference => {
  try {
    const store = storage ?? globalThis.localStorage;
    const raw = store.getItem(THEME_STORAGE_KEY);
    if (raw === null || raw === "") return DEFAULT_THEME_PREFERENCE;
    return normalizeThemePreference(JSON.parse(raw) as unknown);
  } catch {
    return DEFAULT_THEME_PREFERENCE;
  }
};

export const writeThemePreference = (
  preference: ThemePreference,
  storage?: Storage | null,
): void => {
  try {
    const store = storage ?? globalThis.localStorage;
    store.setItem(THEME_STORAGE_KEY, JSON.stringify(preference));
  } catch {
    // 隐私模式或存储受限时静默保留内存态，不阻断页面交互。
  }
};

export const getSystemPrefersDark = (): boolean => {
  try {
    return (
      typeof globalThis.matchMedia === "function" &&
      globalThis.matchMedia("(prefers-color-scheme: dark)").matches
    );
  } catch {
    return false;
  }
};

const notifyNativeWindowTheme = (themeId: ThemeId, followSystem = false): void => {
  try {
    postNativeWindowMessage(
      followSystem
        ? { type: "chat-archive-window", action: "theme", theme: themeId, followSystem: true }
        : { type: "chat-archive-window", action: "theme", theme: themeId },
    );
  } catch {
    // 浏览器或受限宿主环境下静默忽略，不阻断页面切换主题。
  }
};

export interface ApplyThemeOptions {
  readonly followSystem?: boolean;
}

export const applyThemeToDocument = (
  themeId: ThemeId,
  doc: Document = globalThis.document,
  options?: ApplyThemeOptions,
): void => {
  const definition = getThemeDefinition(themeId);
  const root = doc.documentElement;
  root.dataset.theme = definition.id;
  root.dataset.colorScheme = definition.scheme;
  const meta = doc.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (meta !== null) meta.content = definition.themeColor;
  notifyNativeWindowTheme(definition.id, options?.followSystem === true);
};

export const currentDocumentTheme = (doc: Document = globalThis.document): ThemeId => {
  const raw = doc.documentElement.dataset.theme;
  return isThemeId(raw) ? raw : DEFAULT_THEME_ID;
};
