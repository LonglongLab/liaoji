export interface NativeMessages {
  postMessage: (message: object) => void;
  addEventListener: (name: "message", callback: (event: MessageEvent<unknown>) => void) => void;
  removeEventListener: (name: "message", callback: (event: MessageEvent<unknown>) => void) => void;
}

export interface NativeWindowSnapshot {
  readonly available: boolean;
  readonly maximized: boolean;
}

// 按宿主 `chrome.webview` 实例缓存已确认的原生窗口状态：
// 同一桌面端会话内切换路由时 `<AppShell>` 与 `<NativeWindowControls>` 会重新挂载，
// 同步读回已确认状态可避免顶栏 `.has-native-controls` 与最小化/最大化/关闭按钮闪跳；
// 同时用 WeakMap 隔离不同宿主对象，不污染单测里的独立 mock。
const hostSnapshots = new WeakMap<object, NativeWindowSnapshot>();

export const getNativeWebView = (): NativeMessages | undefined => {
  const host = globalThis as typeof globalThis & { chrome?: { webview?: NativeMessages } };
  const webview = host.chrome?.webview;
  if (
    webview === undefined ||
    typeof webview.postMessage !== "function" ||
    typeof webview.addEventListener !== "function"
  ) {
    return undefined;
  }
  return webview;
};

export const readNativeWindowSnapshot = (
  webview: NativeMessages | undefined = getNativeWebView(),
): NativeWindowSnapshot => {
  if (webview === undefined) return { available: false, maximized: false };
  return hostSnapshots.get(webview) ?? { available: false, maximized: false };
};

export const rememberNativeWindowSnapshot = (
  webview: NativeMessages,
  maximized: boolean,
): void => {
  hostSnapshots.set(webview, { available: true, maximized });
};
