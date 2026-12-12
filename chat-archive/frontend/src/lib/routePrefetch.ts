import type { RouteLocationRaw, Router } from "vue-router";

const prefetchedPaths = new Set<string>();

type LazyComponentLoader = () => Promise<unknown>;

const isLazyLoader = (value: unknown): value is LazyComponentLoader =>
  typeof value === "function" && value.length === 0 && !("props" in value);

/**
 * 静默预加载目标路由的懒加载组件 chunk（仅公开不可变静态资源，不含用户数据，PSU-2.320）。
 * 同路径自动去重；测试桩缺少 `resolve` 或网络失败时静默跳过，由真实导航兜底。
 */
export const prefetchRouteChunks = (
  router: Partial<Pick<Router, "resolve">> | null | undefined,
  to: RouteLocationRaw,
): void => {
  if (router === null || router === undefined || typeof router.resolve !== "function") return;
  let resolved;
  try {
    resolved = router.resolve(to);
  } catch {
    return;
  }
  const key = resolved.path;
  if (prefetchedPaths.has(key)) return;
  prefetchedPaths.add(key);
  for (const record of resolved.matched) {
    const components = record.components;
    if (components === null || components === undefined) continue;
    for (const component of Object.values(components)) {
      if (isLazyLoader(component)) {
        try {
          void Promise.resolve(component()).catch(() => {
            prefetchedPaths.delete(key);
          });
        } catch {
          prefetchedPaths.delete(key);
        }
      }
    }
  }
};

/** 在浏览器空闲时预热目标路由；返回取消函数用于组件卸载清理。 */
export const scheduleRoutePrefetch = (
  router: Partial<Pick<Router, "resolve">> | null | undefined,
  to: RouteLocationRaw,
): (() => void) => {
  const run = (): void => prefetchRouteChunks(router, to);
  const host = globalThis as {
    requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number;
    cancelIdleCallback?: (id: number) => void;
  };
  if (typeof host.requestIdleCallback === "function") {
    const id = host.requestIdleCallback(run, { timeout: 600 });
    return () => host.cancelIdleCallback?.(id);
  }
  const timer = globalThis.setTimeout(run, 120);
  return () => globalThis.clearTimeout(timer);
};

export const resetRoutePrefetchForTests = (): void => {
  prefetchedPaths.clear();
};
