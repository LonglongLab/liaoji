import { defineStore } from "pinia";
import { computed, ref } from "vue";

import {
  applyThemeToDocument,
  DEFAULT_THEME_ID,
  getSystemPrefersDark,
  getThemeDefinition,
  isLightThemeId,
  isPublicSharePath,
  readThemePreference,
  resolveThemeId,
  THEME_STORAGE_KEY,
  writeThemePreference,
  type ColorScheme,
  type LightThemeId,
  type ThemeDefinition,
  type ThemeId,
  type ThemePreference,
} from "@/lib/theme";

export const useThemeStore = defineStore("theme", () => {
  const theme = ref<ThemeId>(DEFAULT_THEME_ID);
  const lightTheme = ref<LightThemeId>(DEFAULT_THEME_ID);
  const followSystem = ref(false);
  const systemDark = ref(false);
  const shareLocked = ref(false);

  let initialized = false;
  let mediaQuery: MediaQueryList | null = null;
  let onMediaChange: ((event: MediaQueryListEvent) => void) | null = null;
  let onStorage: ((event: StorageEvent) => void) | null = null;

  const preference = computed<ThemePreference>(() => ({
    theme: theme.value,
    followSystem: followSystem.value,
    lightTheme: lightTheme.value,
  }));

  const resolvedTheme = computed<ThemeId>(() =>
    shareLocked.value ? DEFAULT_THEME_ID : resolveThemeId(preference.value, systemDark.value),
  );

  const definition = computed<ThemeDefinition>(() => getThemeDefinition(resolvedTheme.value));
  const resolvedScheme = computed<ColorScheme>(() => definition.value.scheme);

  const applyCurrent = (): void => {
    applyThemeToDocument(resolvedTheme.value, globalThis.document, {
      followSystem: followSystem.value && !shareLocked.value,
    });
  };

  const loadFromPreference = (next: ThemePreference): void => {
    theme.value = next.theme;
    lightTheme.value = next.lightTheme;
    followSystem.value = next.followSystem;
  };

  const initialize = (pathname?: string): void => {
    loadFromPreference(readThemePreference());
    systemDark.value = getSystemPrefersDark();
    shareLocked.value = isPublicSharePath(pathname);
    applyCurrent();

    if (initialized) return;
    initialized = true;

    if (typeof globalThis.matchMedia === "function") {
      mediaQuery = globalThis.matchMedia("(prefers-color-scheme: dark)");
      onMediaChange = (event: MediaQueryListEvent): void => {
        systemDark.value = event.matches;
        applyCurrent();
      };
      mediaQuery.addEventListener("change", onMediaChange);
    }

    onStorage = (event: StorageEvent): void => {
      if (event.storageArea !== null) {
        try {
          if (event.storageArea !== globalThis.localStorage) return;
        } catch {
          return;
        }
      }
      // 既响应主题键更新，也响应其他标签页执行 localStorage.clear()（key === null）；
      // 一律重读当前最新存储值，避免乱序送达的旧 StorageEvent.newValue 覆盖新状态。
      if (event.key !== null && event.key !== THEME_STORAGE_KEY) return;
      loadFromPreference(readThemePreference());
      applyCurrent();
    };
    globalThis.addEventListener("storage", onStorage);
  };

  const setTheme = (nextTheme: ThemeId): void => {
    theme.value = nextTheme;
    if (isLightThemeId(nextTheme)) {
      lightTheme.value = nextTheme;
    } else {
      // 用户显式点选深色主题时退出「跟随系统」，避免白天点曜墨深宵却立刻被系统浅色弹回。
      followSystem.value = false;
    }
    writeThemePreference(preference.value);
    applyCurrent();
  };

  const setFollowSystem = (enabled: boolean): void => {
    followSystem.value = enabled;
    writeThemePreference(preference.value);
    applyCurrent();
  };

  const setShareLightLock = (locked: boolean): void => {
    if (locked !== shareLocked.value) {
      shareLocked.value = locked;
      applyCurrent();
    }
  };

  const syncForRoute = (pathname: string): void => {
    setShareLightLock(isPublicSharePath(pathname));
  };

  const dispose = (): void => {
    if (mediaQuery !== null && onMediaChange !== null) {
      mediaQuery.removeEventListener("change", onMediaChange);
    }
    if (onStorage !== null) {
      globalThis.removeEventListener("storage", onStorage);
    }
    mediaQuery = null;
    onMediaChange = null;
    onStorage = null;
    initialized = false;
  };

  return {
    theme,
    lightTheme,
    followSystem,
    systemDark,
    shareLocked,
    preference,
    resolvedTheme,
    resolvedScheme,
    definition,
    initialize,
    setTheme,
    setFollowSystem,
    setShareLightLock,
    syncForRoute,
    dispose,
  };
});
