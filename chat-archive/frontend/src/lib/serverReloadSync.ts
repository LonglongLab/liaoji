import type { ArchiveApi } from "@/api/archiveApi";

export interface ServerReloadChannel {
  readonly post: (message: unknown) => void;
  readonly listen: (handler: (data: unknown) => void) => void;
  readonly close: () => void;
}

export const SERVER_RELOAD_CHANNEL_NAME = "chat-archive-server-reload-v1";
const MESSAGE_KIND = "chat-archive-server-reload";
const POST_RELOAD_VERSION_KEY = "liaoji:server-update-reloaded";
const LAST_RELOADED_VERSION_KEY = "liaoji:server-reload-seen";
const HANDOFF_POLL_MS = 1000;
const HANDOFF_TIMEOUT_MS = 120_000;

interface ServerReloadController {
  readonly announce: (version: string) => void;
  readonly handoffPendingReload: (fromVersion: string) => void;
  readonly dispose: () => void;
}

let activeController: ServerReloadController | null = null;

export const browserServerReloadChannel = (): ServerReloadChannel | null => {
  if (typeof BroadcastChannel === "undefined") return null;
  const channel = new BroadcastChannel(SERVER_RELOAD_CHANNEL_NAME);
  return {
    post: (message) => {
      channel.postMessage(message);
    },
    listen: (handler) => {
      channel.onmessage = (event: MessageEvent) => {
        handler(event.data);
      };
    },
    close: () => {
      channel.close();
    },
  };
};

export const reloadVersionOf = (data: unknown): string | null => {
  if (typeof data !== "object" || data === null) return null;
  const { kind, version } = data as { kind?: unknown; version?: unknown };
  if (kind !== MESSAGE_KIND || typeof version !== "string") return null;
  const trimmed = version.trim();
  return trimmed.length > 0 && trimmed.length <= 64 ? trimmed : null;
};

export const rememberPostReloadVersion = (version: string): void => {
  try {
    globalThis.window.sessionStorage.setItem(POST_RELOAD_VERSION_KEY, version);
  } catch {
    // 隐私模式或存储受限时跳过一次性提示落盘，不影响正常刷新。
  }
};

export const markServerVersionReloaded = (version: string): void => {
  try {
    globalThis.window.sessionStorage.setItem(LAST_RELOADED_VERSION_KEY, version);
  } catch {
    // 存储不可用时跳过去重标记，不影响正常刷新。
  }
};

export const consumePostReloadVersion = (): string | null => {
  try {
    const storage = globalThis.window.sessionStorage;
    const value = storage.getItem(POST_RELOAD_VERSION_KEY);
    if (value !== null) storage.removeItem(POST_RELOAD_VERSION_KEY);
    return value !== null && value.trim().length > 0 ? value.trim() : null;
  } catch {
    return null;
  }
};

export const announceServerVersionReload = (version: string): void => {
  activeController?.announce(version);
};

export const handoffPendingServerReload = (fromVersion: string): void => {
  activeController?.handoffPendingReload(fromVersion);
};

export interface InstallServerReloadSyncOptions {
  readonly api: Pick<ArchiveApi, "getRemoteUpdateStatus">;
  readonly channel: ServerReloadChannel | null;
  readonly shouldReload?: () => boolean;
  readonly reload?: () => void;
  readonly pollIntervalMs?: number;
  readonly handoffTimeoutMs?: number;
}

export const installServerReloadSync = (
  options: InstallServerReloadSyncOptions,
): ServerReloadController => {
  activeController?.dispose();

  const pollIntervalMs = options.pollIntervalMs ?? HANDOFF_POLL_MS;
  const handoffTimeoutMs = options.handoffTimeoutMs ?? HANDOFF_TIMEOUT_MS;
  const shouldReload = options.shouldReload ?? (() => true);
  const reload =
    options.reload ??
    (() => {
      globalThis.window.location.reload();
    });

  const state: {
    handoffTimer: ReturnType<typeof globalThis.setTimeout> | null;
    handoffVersion: string | null;
    handoffDeadline: number;
    polling: boolean;
    disposed: boolean;
  } = {
    handoffTimer: null,
    handoffVersion: null,
    handoffDeadline: 0,
    polling: false,
    disposed: false,
  };

  const stopHandoff = (): void => {
    if (state.handoffTimer !== null) {
      globalThis.clearTimeout(state.handoffTimer);
      state.handoffTimer = null;
    }
    state.handoffVersion = null;
    state.handoffDeadline = 0;
  };

  const triggerReloadOnce = (version: string): void => {
    if (state.disposed || !shouldReload()) return;
    try {
      const storage = globalThis.window.sessionStorage;
      if (storage.getItem(LAST_RELOADED_VERSION_KEY) === version) return;
      storage.setItem(LAST_RELOADED_VERSION_KEY, version);
    } catch {
      // 存储不可用时仍执行一次刷新
    }
    reload();
  };

  const announce = (version: string): void => {
    if (state.disposed) return;
    stopHandoff();
    try {
      options.channel?.post({ kind: MESSAGE_KIND, version });
    } catch {
      // 广播失败不影响当前页刷新
    }
  };

  const isStillTracking = (expectedFrom: string): boolean =>
    !state.disposed && state.handoffVersion === expectedFrom;

  const pollOnce = async (): Promise<void> => {
    if (state.disposed || state.handoffVersion === null || state.polling) return;
    state.polling = true;
    const expectedFrom = state.handoffVersion;
    try {
      const status = await options.api.getRemoteUpdateStatus();
      if (!isStillTracking(expectedFrom)) return;
      if (status.current_version !== expectedFrom) {
        const nextVersion = status.current_version;
        stopHandoff();
        announce(nextVersion);
        triggerReloadOnce(nextVersion);
        return;
      }
      if (status.phase === "idle" && status.last_error_code !== null) {
        stopHandoff();
        return;
      }
    } catch {
      // 服务端重启瞬间 502/网络错误属正常窗口，继续轮询至超时
    } finally {
      state.polling = false;
    }
    if (!isStillTracking(expectedFrom)) return;
    if (Date.now() >= state.handoffDeadline) {
      stopHandoff();
      return;
    }
    state.handoffTimer = globalThis.setTimeout(() => {
      void pollOnce();
    }, pollIntervalMs);
  };

  const handoffPendingReload = (fromVersion: string): void => {
    if (state.disposed || !fromVersion.trim()) return;
    stopHandoff();
    state.handoffVersion = fromVersion;
    state.handoffDeadline = Date.now() + handoffTimeoutMs;
    state.handoffTimer = globalThis.setTimeout(() => {
      void pollOnce();
    }, pollIntervalMs);
  };

  options.channel?.listen((data) => {
    const version = reloadVersionOf(data);
    if (version !== null) {
      stopHandoff();
      triggerReloadOnce(version);
    }
  });

  const controller: ServerReloadController = {
    announce,
    handoffPendingReload,
    dispose: () => {
      if (state.disposed) return;
      state.disposed = true;
      stopHandoff();
      options.channel?.close();
      if (activeController === controller) activeController = null;
    },
  };
  activeController = controller;
  return controller;
};
