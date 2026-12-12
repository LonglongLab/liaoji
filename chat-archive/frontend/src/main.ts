import { QueryClient, VueQueryPlugin } from "@tanstack/vue-query";
import { createPinia } from "pinia";
import { createApp, nextTick } from "vue";
import PrimeVue from "primevue/config";
import { uiOptions } from "./lib/uiTheme";

import App from "./App.vue";
import { type ArchiveApi, createArchiveApi } from "./api/archiveApi";
import { archiveApiKey } from "./api/injection";
import { registerPrivateQueryClient } from "./lib/privateCaches";
import { installNativeWindowVisibility } from "./lib/nativeWindowVisibility";
import { browserReauthChannel } from "./lib/reauthChannel";
import { installReauthSync } from "./lib/reauthSync";
import { browserServerReloadChannel, installServerReloadSync } from "./lib/serverReloadSync";
import { installWorkspaceGuard, router } from "./router";
import { isShareWorkspace } from "./lib/workspaceRouting";
import { useCapabilityStore } from "./stores/capabilities";
import { useThemeStore } from "./stores/theme";
import "./styles/themes.css";
import "../../backend/src/chat_archive/transcript.css";
import "./styles/main.css";
import "./styles/actionControls.css";
import "./styles/appNotice.css";

// 服务端发版后，已打开页面的懒加载路由 chunk 可能失效；一次性重载到目标路径避免静默无反应。
const CHUNK_RELOAD_KEY = "liaoji:chunk-reload-target";
const recoverStaleChunkNavigation = (targetPath?: string): void => {
  if (typeof window === "undefined") return;
  const nextUrl = targetPath && targetPath.startsWith("/") ? targetPath : window.location.href;
  try {
    if (window.sessionStorage.getItem(CHUNK_RELOAD_KEY) === nextUrl) return;
    window.sessionStorage.setItem(CHUNK_RELOAD_KEY, nextUrl);
  } catch {
    // 隐私模式或存储受限时仍尝试一次整页跳转
  }
  window.location.assign(nextUrl);
};

window.addEventListener("vite:preloadError", (event) => {
  event.preventDefault();
  recoverStaleChunkNavigation();
});

const isDynamicImportError = (error: unknown): boolean => {
  if (!(error instanceof Error)) return false;
  return /dynamically imported module|Importing a module script failed|Failed to fetch|Loading chunk/i.test(
    error.message,
  );
};

const app = createApp(App);
const pinia = createPinia();
app.use(pinia);
const themeStore = useThemeStore(pinia);
themeStore.initialize();
app.use(PrimeVue, uiOptions);
installNativeWindowVisibility();
const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});
registerPrivateQueryClient(queryClient);
app.use(VueQueryPlugin, { queryClient });
// 会话失效时把端类型与能力清单作废，再让守卫按认证轴把人送回登录页。
// 只有这一处拦截 401：散在各视图里判会漏，而漏一处就是一条走不出去的死路。
// 423（日常解锁到期，PSU-2.213）同理：会话还在，但要先去锁定页，并清掉已拉到的私人数据。
const api: ArchiveApi = createArchiveApi({
  onUnauthenticated: () => {
    const capabilities = useCapabilityStore();
    capabilities.loaded = false;
    capabilities.clearRemoteStatus();
    void router.replace("/login");
  },
  onReauthRequired: () => {
    reauthSync.onReauthRequired();
  },
});
// 423、其他标签页的广播、bfcache 恢复，都由这一处处理。本机端没有日常解锁，不开广播通道。
const reauthSync = installReauthSync({
  router,
  api,
  channel: __APP_TARGET__ === "remote" ? browserReauthChannel() : null,
});
if (__APP_TARGET__ !== "local") {
  installServerReloadSync({
    api,
    channel: browserServerReloadChannel(),
    shouldReload: () =>
      useCapabilityStore().deployment === "remote" &&
      !isShareWorkspace(router.currentRoute.value.meta.workspace),
  });
}
app.use(router);
app.provide(archiveApiKey, api);
installWorkspaceGuard(router, api);
router.onError((error, to) => {
  if (isDynamicImportError(error)) {
    recoverStaleChunkNavigation(to.fullPath);
  }
});
router.afterEach((to, _from, failure) => {
  if (failure) return;
  themeStore.setShareLightLock(isShareWorkspace(to.meta.workspace));
  try {
    window.sessionStorage.removeItem(CHUNK_RELOAD_KEY);
  } catch {
    // ignore storage errors
  }
});
// 从往返缓存（bfcache）恢复的页面不经过路由守卫：锁定后按「返回」可能把旧页面原样
// 带回来。恢复时重新问一次端状态；公开分享页不受影响。
window.addEventListener("pageshow", (event) => {
  if (event.persisted) void reauthSync.recheck();
});
app.mount("#app");
// A window alone is insufficient: wait for initial routing, capability loading
// and Vue's first completed render. Only the local desktop reports health.
if (__APP_TARGET__ === "local") {
  void router.isReady().then(async () => {
    await nextTick();
    if (useCapabilityStore().loaded) await api.markLaunchHealthy();
  }).catch(() => undefined);
}
