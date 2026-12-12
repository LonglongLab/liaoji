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

const INTERACTIVE_TITLEBAR_SELECTOR = [
  "button",
  "a",
  "input",
  "textarea",
  "select",
  "[role='button']",
  "[role='dialog']",
  "[contenteditable='true']",
  ".account-switcher-layer",
  ".native-window-controls",
  ".task-pill-popover",
].join(", ");

export const TITLEBAR_DRAG_THRESHOLD_PX = 3;

export const isInteractiveTitlebarTarget = (
  target: EventTarget | null,
  boundary: EventTarget | null = null,
): boolean => {
  const element =
    target instanceof Element
      ? target
      : target instanceof Node
        ? target.parentElement
        : null;
  if (element === null) return false;
  const matched = element.closest(INTERACTIVE_TITLEBAR_SELECTOR);
  if (matched === null) return false;
  if (boundary instanceof Node) {
    return boundary.contains(matched);
  }
  return true;
};

export interface NativeTitlebarDragController {
  onMouseDown: (event: MouseEvent) => void;
  onDoubleClick: (event: MouseEvent) => void;
  onDragStart: (event: DragEvent) => void;
  dispose: () => void;
}

/**
 * 统一托管桌面端原生标题栏拖拽与防误选（PSU-2.315）：
 * - 在非交互顶栏区域按下左键即同步 `preventDefault()` 并清空残留选区，杜绝 WebKit
 *   因拖拽跨区顺手框选文字及触发文本 `dragstart` 虚影；
 * - 仅在单次按下（`detail === 1`）并移动达到阈值后发一次原生 `start-drag`（macOS
 *   走 `performWindowDragWithEvent:`，Windows 走 `WM_NCLBUTTONDOWN/HTCAPTION`），
 *   立刻卸载临时监听，不吞掉双击缩放/最大化，也不再依赖 `pywebview` 的 JS 挪窗回路。
 */
export const createNativeTitlebarDragController = (options: {
  isReady: () => boolean;
  startDrag: () => void;
  toggleMaximize: () => void;
}): NativeTitlebarDragController => {
  let cleanupPending: (() => void) | null = null;

  const cancelPending = (): void => {
    cleanupPending?.();
    cleanupPending = null;
  };

  const onMouseDown = (event: MouseEvent): void => {
    if (!options.isReady() || event.button !== 0) return;
    if (isInteractiveTitlebarTarget(event.target, event.currentTarget)) return;

    event.preventDefault();
    const selection = globalThis.getSelection();
    if (selection !== null && !selection.isCollapsed) {
      selection.removeAllRanges();
    }

    cancelPending();
    if (event.detail !== 1) return;

    const startX = event.clientX;
    const startY = event.clientY;

    const onMove = (moveEvent: MouseEvent): void => {
      if ((moveEvent.buttons & 1) === 0) {
        cancelPending();
        return;
      }
      if (
        Math.abs(moveEvent.clientX - startX) >= TITLEBAR_DRAG_THRESHOLD_PX ||
        Math.abs(moveEvent.clientY - startY) >= TITLEBAR_DRAG_THRESHOLD_PX
      ) {
        cancelPending();
        options.startDrag();
      }
    };

    const onCancel = (): void => {
      cancelPending();
    };

    globalThis.addEventListener("mousemove", onMove);
    globalThis.addEventListener("mouseup", onCancel);
    globalThis.addEventListener("blur", onCancel);
    globalThis.addEventListener("dragstart", onCancel);
    globalThis.addEventListener("pointercancel", onCancel);

    cleanupPending = () => {
      globalThis.removeEventListener("mousemove", onMove);
      globalThis.removeEventListener("mouseup", onCancel);
      globalThis.removeEventListener("blur", onCancel);
      globalThis.removeEventListener("dragstart", onCancel);
      globalThis.removeEventListener("pointercancel", onCancel);
    };
  };

  const onDoubleClick = (event: MouseEvent): void => {
    if (!options.isReady()) return;
    if (isInteractiveTitlebarTarget(event.target, event.currentTarget)) return;
    event.preventDefault();
    cancelPending();
    options.toggleMaximize();
  };

  const onDragStart = (event: DragEvent): void => {
    if (!options.isReady()) return;
    event.preventDefault();
    cancelPending();
  };

  return {
    onMouseDown,
    onDoubleClick,
    onDragStart,
    dispose: cancelPending,
  };
};
