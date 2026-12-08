export type NativeWindowPlatform = "windows" | "macos";

export interface NativeMessages {
  postMessage: (message: object) => void;
  addEventListener: (name: "message", callback: (event: MessageEvent<unknown>) => void) => void;
  removeEventListener: (name: "message", callback: (event: MessageEvent<unknown>) => void) => void;
}

export interface MacosMessageHandler {
  postMessage: (message: unknown) => void;
}

export interface NativeWindowHost {
  readonly platform: NativeWindowPlatform;
  readonly token: object;
  postMessage: (message: object) => void;
  subscribe: (callback: (payload: unknown) => void) => () => void;
}

export interface NativeWindowSnapshot {
  readonly available: boolean;
  readonly platform: NativeWindowPlatform | null;
  readonly maximized: boolean;
  readonly fullscreen: boolean;
  readonly titlebarInsetLeft: number;
}

export const DEFAULT_MACOS_TITLEBAR_INSET = 78;
export const MACOS_WINDOW_STATE_EVENT = "chat-archive-window-state";

export const EMPTY_NATIVE_WINDOW_SNAPSHOT: NativeWindowSnapshot = {
  available: false,
  platform: null,
  maximized: false,
  fullscreen: false,
  titlebarInsetLeft: 0,
};

// 按宿主通道实例缓存已确认的原生窗口状态：
// 同一桌面端会话内切换路由时 `<AppShell>` 与 `<NativeWindowControls>` 会重新挂载，
// 同步读回已确认状态可避免顶栏 `.has-native-controls` / `.has-macos-chrome` 闪跳；
// 同时用 WeakMap 隔离不同宿主对象，不污染单测里的独立 mock。
const hostSnapshots = new WeakMap<object, NativeWindowSnapshot>();

export const getNativeWebView = (): NativeMessages | undefined => {
  const host = globalThis as typeof globalThis & { chrome?: { webview?: NativeMessages } };
  const webview = host.chrome?.webview;
  if (
    webview === undefined ||
    typeof webview.postMessage !== "function" ||
    typeof webview.addEventListener !== "function" ||
    typeof webview.removeEventListener !== "function"
  ) {
    return undefined;
  }
  return webview;
};

export const getMacosWindowHandler = (): MacosMessageHandler | undefined => {
  const host = globalThis as typeof globalThis & {
    webkit?: { messageHandlers?: { liaojiWindow?: MacosMessageHandler } };
  };
  const handler = host.webkit?.messageHandlers?.liaojiWindow;
  if (handler === undefined || typeof handler.postMessage !== "function") {
    return undefined;
  }
  return handler;
};

export const getNativeWindowHost = (): NativeWindowHost | undefined => {
  const winWebview = getNativeWebView();
  if (winWebview !== undefined) {
    return {
      platform: "windows",
      token: winWebview,
      postMessage: (message: object) => {
        winWebview.postMessage(message);
      },
      subscribe: (callback: (payload: unknown) => void) => {
        const listener = (event: MessageEvent<unknown>): void => {
          callback(event.data);
        };
        winWebview.addEventListener("message", listener);
        return () => {
          winWebview.removeEventListener("message", listener);
        };
      },
    };
  }
  const macHandler = getMacosWindowHandler();
  if (macHandler !== undefined) {
    return {
      platform: "macos",
      token: macHandler,
      postMessage: (message: object) => {
        macHandler.postMessage(JSON.stringify(message));
      },
      subscribe: (callback: (payload: unknown) => void) => {
        const listener = (event: Event): void => {
          callback((event as CustomEvent<unknown>).detail);
        };
        globalThis.addEventListener(MACOS_WINDOW_STATE_EVENT, listener);
        return () => {
          globalThis.removeEventListener(MACOS_WINDOW_STATE_EVENT, listener);
        };
      },
    };
  }
  return undefined;
};

export const postNativeWindowMessage = (message: object): boolean => {
  const host = globalThis as typeof globalThis & {
    chrome?: { webview?: { postMessage?: (msg: object) => void } };
  };
  if (typeof host.chrome?.webview?.postMessage === "function") {
    host.chrome.webview.postMessage(message);
    return true;
  }
  const macHandler = getMacosWindowHandler();
  if (macHandler !== undefined) {
    macHandler.postMessage(JSON.stringify(message));
    return true;
  }
  return false;
};

export const readNativeWindowSnapshot = (
  host: NativeWindowHost | undefined = getNativeWindowHost(),
): NativeWindowSnapshot => {
  if (host === undefined) return EMPTY_NATIVE_WINDOW_SNAPSHOT;
  const cached = hostSnapshots.get(host.token);
  if (cached !== undefined) return cached;
  if (host.platform === "macos") {
    return {
      available: true,
      platform: "macos",
      maximized: false,
      fullscreen: false,
      titlebarInsetLeft: DEFAULT_MACOS_TITLEBAR_INSET,
    };
  }
  return EMPTY_NATIVE_WINDOW_SNAPSHOT;
};

export const rememberNativeWindowSnapshot = (
  host: NativeWindowHost | object,
  state:
    | boolean
    | {
        platform: NativeWindowPlatform;
        maximized: boolean;
        fullscreen?: boolean;
        titlebarInsetLeft?: number;
      },
): NativeWindowSnapshot => {
  const token =
    "token" in host && typeof host.token === "object" ? host.token : host;
  const snapshot: NativeWindowSnapshot =
    typeof state === "boolean"
      ? {
          available: true,
          platform: "windows",
          maximized: state,
          fullscreen: false,
          titlebarInsetLeft: 0,
        }
      : {
          available: true,
          platform: state.platform,
          maximized: state.maximized,
          fullscreen: state.fullscreen === true,
          titlebarInsetLeft:
            state.platform === "macos"
              ? state.fullscreen === true
                ? 0
                : Math.max(0, Math.round(state.titlebarInsetLeft ?? DEFAULT_MACOS_TITLEBAR_INSET))
              : 0,
        };
  hostSnapshots.set(token, snapshot);
  return snapshot;
};

export const syncDocumentMacosChrome = (
  snapshot: NativeWindowSnapshot,
  doc: Document = globalThis.document,
): void => {
  const root = doc.documentElement;
  if (snapshot.available && snapshot.platform === "macos") {
    root.dataset.macosChrome = "1";
    if (snapshot.fullscreen) {
      root.dataset.macosFullscreen = "1";
      root.style.removeProperty("--macos-titlebar-inset");
    } else {
      delete root.dataset.macosFullscreen;
      const inset = snapshot.titlebarInsetLeft > 0 ? snapshot.titlebarInsetLeft : DEFAULT_MACOS_TITLEBAR_INSET;
      root.style.setProperty("--macos-titlebar-inset", `${String(inset)}px`);
    }
    return;
  }
  delete root.dataset.macosChrome;
  delete root.dataset.macosFullscreen;
  root.style.removeProperty("--macos-titlebar-inset");
};
