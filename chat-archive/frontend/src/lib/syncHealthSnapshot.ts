import { ArchiveApiError, type SyncHealth } from "@/api/archiveApi";

export const SYNC_HEALTH_STALE_MS = 15_000;
export const REMOTE_ACCOUNTS_PROBE_STALE_MS = 5 * 60_000;

const SNAPSHOT_STORAGE_PREFIX = "liaoji:sync-health-snapshot:";
const SNAPSHOT_MAX_AGE_MS = 24 * 60 * 60 * 1000;
const CLOCK_SKEW_TOLERANCE_MS = 60_000;

export interface SyncHealthCacheEntry {
  readonly data: SyncHealth;
  readonly updatedAt: number;
}

const storageKey = (accountId: string): string => `${SNAPSHOT_STORAGE_PREFIX}${accountId}`;

const isSyncHealthPayload = (value: unknown): value is SyncHealth => {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.configured === "boolean" &&
    typeof candidate.overall_status === "string" &&
    typeof candidate.pending_message_count === "number" &&
    typeof candidate.pending_attachment_count === "number" &&
    typeof candidate.retry_batch_count === "number" &&
    typeof candidate.conflict_count === "number" &&
    typeof candidate.remote_service_status === "string" &&
    typeof candidate.object_storage_status === "string" &&
    Array.isArray(candidate.issue_codes) &&
    candidate.issue_codes.every((code) => typeof code === "string")
  );
};

const safeStorage = (): Storage | null => {
  try {
    return typeof globalThis.localStorage === "undefined" ? null : globalThis.localStorage;
  } catch {
    return null;
  }
};

export const clearSyncHealthSnapshot = (accountId: string | null): void => {
  if (accountId === null || accountId === "") return;
  const storage = safeStorage();
  if (storage === null) return;
  try {
    storage.removeItem(storageKey(accountId));
  } catch {
    // 隐私模式或存储受限时忽略清理失败。
  }
};

export const readSyncHealthSnapshot = (
  accountId: string | null,
  nowMs: number = Date.now(),
): SyncHealthCacheEntry | null => {
  if (accountId === null || accountId === "") return null;
  const storage = safeStorage();
  if (storage === null) return null;
  try {
    const raw = storage.getItem(storageKey(accountId));
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) {
      clearSyncHealthSnapshot(accountId);
      return null;
    }
    const record = parsed as Record<string, unknown>;
    const updatedAt = record.updatedAt;
    const data = record.data;
    if (
      typeof updatedAt !== "number" ||
      !Number.isFinite(updatedAt) ||
      updatedAt <= 0 ||
      updatedAt > nowMs + CLOCK_SKEW_TOLERANCE_MS ||
      nowMs - updatedAt > SNAPSHOT_MAX_AGE_MS ||
      !isSyncHealthPayload(data)
    ) {
      clearSyncHealthSnapshot(accountId);
      return null;
    }
    return { data, updatedAt };
  } catch {
    clearSyncHealthSnapshot(accountId);
    return null;
  }
};

export const writeSyncHealthSnapshot = (
  accountId: string | null,
  data: SyncHealth,
  updatedAt: number,
): void => {
  if (accountId === null || accountId === "") return;
  if (!data.configured) {
    clearSyncHealthSnapshot(accountId);
    return;
  }
  const storage = safeStorage();
  if (storage === null) return;
  try {
    storage.setItem(storageKey(accountId), JSON.stringify({ data, updatedAt }));
  } catch {
    // 存储配额不足时静默降级为仅内存查询。
  }
};

export const syncHealthForDisplay = (
  health: SyncHealth | undefined,
  error: unknown,
): SyncHealth | undefined => {
  if (error == null) return health;
  const transient = error instanceof ArchiveApiError
    ? ["REMOTE_UNAVAILABLE", "REMOTE_BUSY", "SERVICE_UNAVAILABLE"].includes(error.code)
    : error instanceof TypeError;
  if (health === undefined || !transient) return undefined;
  return {
    ...health,
    overall_status: "unavailable",
    remote_service_status: "unavailable",
    object_storage_status: "unknown",
  };
};
