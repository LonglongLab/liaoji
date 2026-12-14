import type { ServerUpdateStatus } from "@/api/archiveApi";

const REMOTE_POSTPONED_KEY = "chat-archive:remote-update-reminder:postponed";
const REMOTE_BUBBLE_DISMISSED_KEY = "chat-archive:remote-update-reminder:bubble-dismissed-version";
export const REMOTE_UPDATE_REMINDER_POSTPONE_MS = 24 * 60 * 60 * 1000;
// 远程服务端与浏览器分处两台设备，允许正常 NTP 钟差（10 分钟）而不把暂缓判成过期。
export const REMOTE_UPDATE_POSTPONE_MAX_SKEW_MS = 10 * 60 * 1000;

const read = (key: string): string | null => {
  try {
    return globalThis.localStorage.getItem(key);
  } catch {
    return null;
  }
};

const write = (key: string, value: string): void => {
  try {
    globalThis.localStorage.setItem(key, value);
  } catch {
    // 无痕模式或浏览器存储受限时继续正常提醒。
  }
};

const SEMVER_RE =
  /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/;

const parseSemver = (
  value: string,
): { core: [number, number, number]; prerelease: Array<number | string> } | null => {
  const match = SEMVER_RE.exec(value.trim());
  if (match === null) return null;
  const core: [number, number, number] = [
    Number.parseInt(match[1] ?? "0", 10),
    Number.parseInt(match[2] ?? "0", 10),
    Number.parseInt(match[3] ?? "0", 10),
  ];
  const rawPre = match[4];
  const prerelease =
    rawPre === undefined
      ? []
      : rawPre.split(".").map((part) => (/^\d+$/.test(part) ? Number.parseInt(part, 10) : part));
  return { core, prerelease };
};

export const isNewerVersion = (candidate: string, reference: string): boolean => {
  const left = parseSemver(candidate);
  const right = parseSemver(reference);
  if (left === null || right === null) return false;
  for (let index = 0; index < 3; index += 1) {
    const difference = (left.core[index] ?? 0) - (right.core[index] ?? 0);
    if (difference !== 0) return difference > 0;
  }
  const leftIsRelease = left.prerelease.length === 0;
  const rightIsRelease = right.prerelease.length === 0;
  if (leftIsRelease !== rightIsRelease) return leftIsRelease;
  const count = Math.min(left.prerelease.length, right.prerelease.length);
  for (let index = 0; index < count; index += 1) {
    const a = left.prerelease[index];
    const b = right.prerelease[index];
    if (a === undefined || b === undefined || a === b) continue;
    if (typeof a === "number" && typeof b === "number") return a > b;
    if (typeof a === "number") return false;
    if (typeof b === "number") return true;
    return a > b;
  }
  return left.prerelease.length > right.prerelease.length;
};

export const isServerUpdatePostponed = (
  status: ServerUpdateStatus | undefined,
  version: string,
  now: number = Date.now(),
): boolean => {
  if (status === undefined || status.postponed_version !== version) return false;
  const until = status.postponed_until;
  if (typeof until !== "number" || !Number.isFinite(until)) return false;
  const remaining = until - now;
  return (
    remaining > 0 &&
    remaining <= REMOTE_UPDATE_REMINDER_POSTPONE_MS + REMOTE_UPDATE_POSTPONE_MAX_SKEW_MS
  );
};

export const remoteReminderVersion = (status: ServerUpdateStatus | undefined): string | null => {
  if (status === undefined || !status.configured || !status.auto_check_enabled) return null;
  const available = status.available_version;
  if (available === null || !isNewerVersion(available, status.current_version)) return null;
  return available;
};

export const readRemotePostponed = (): { version: string; until: number } | null => {
  const raw = read(REMOTE_POSTPONED_KEY);
  if (raw === null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) return null;
    const { version, until } = parsed as { version?: unknown; until?: unknown };
    if (typeof version !== "string" || typeof until !== "number" || !Number.isFinite(until)) {
      return null;
    }
    return { version, until };
  } catch {
    return null;
  }
};

export const remoteUpdateReminderWasDismissed = (
  version: string,
  now: number = Date.now(),
): boolean => {
  const postponed = readRemotePostponed();
  if (postponed === null || postponed.version !== version) return false;
  const remaining = postponed.until - now;
  return remaining > 0 && remaining <= REMOTE_UPDATE_REMINDER_POSTPONE_MS;
};

export const dismissRemoteUpdateReminder = (
  version: string,
  now: number = Date.now(),
): void => {
  write(
    REMOTE_POSTPONED_KEY,
    JSON.stringify({ version, until: now + REMOTE_UPDATE_REMINDER_POSTPONE_MS }),
  );
};

export const remoteUpdateBubbleWasDismissed = (version: string): boolean =>
  read(REMOTE_BUBBLE_DISMISSED_KEY) === version;

export const dismissRemoteUpdateBubble = (version: string): void => {
  write(REMOTE_BUBBLE_DISMISSED_KEY, version);
};

export const formatServerUpdateClock = (seconds: number | null | undefined): string | null => {
  if (seconds === null || seconds === undefined) return null;
  const at = new Date(seconds * 1000);
  if (Number.isNaN(at.getTime())) return null;
  const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  const today = new Date();
  return at.toDateString() === today.toDateString()
    ? time
    : `${String(at.getMonth() + 1)}月${String(at.getDate())}日 ${time}`;
};

export const describeServerAutoCheckFailure = (
  status: ServerUpdateStatus | null,
): string | null => {
  if (status === null || !status.auto_check_enabled) return null;
  if ((status.consecutive_check_failures ?? 0) <= 0) return null;
  const next = formatServerUpdateClock(status.next_check_at);
  return next === null ? "上次自动检查没连上" : `上次自动检查没连上 · 约 ${next} 重试`;
};

export const describeServerAutoCheckSchedule = (
  status: ServerUpdateStatus | null,
): string | null => {
  if (status === null || !status.auto_check_enabled || status.phase !== "idle") return null;
  if ((status.consecutive_check_failures ?? 0) > 0) return null;
  const next = formatServerUpdateClock(status.next_check_at);
  if (next === null) return null;
  const last = formatServerUpdateClock(status.checked_at);
  return last === null ? `下次约 ${next} 自动检查。` : `上次 ${last} 检查，下次约 ${next}。`;
};

const HOST_UPDATER_LABELS: Record<ServerUpdateStatus["host_updater"]["state"], string> = {
  unavailable: "未启用",
  idle: "已启用 · 空闲",
  requested: "已触发 · 等待执行",
  checking: "正在核验官方清单",
  pulling: "正在拉取新镜像",
  restarting: "正在重建容器",
  verifying: "正在核验服务健康",
  succeeded: "上次升级成功",
  failed: "上次升级失败",
};

export const formatServerHostUpdaterLabel = (
  host: ServerUpdateStatus["host_updater"] | undefined,
): string => (host !== undefined && host.available ? HOST_UPDATER_LABELS[host.state] : "未启用（可选）");

export const formatServerRuntimeModeLabel = (
  mode: ServerUpdateStatus["runtime_mode"] | undefined,
): string => {
  if (mode === "app_layer") return "支持应用层热更新";
  if (mode === "immutable_locked") return "不可变镜像已锁定";
  return "完整镜像模式";
};

export const describeServerUpdatePhase = (
  status: ServerUpdateStatus | null,
  hostLabel: string,
): string | null => {
  if (status === null) return null;
  if (status.phase === "snapshotting") return "正在创建升级前数据库快照。";
  if (status.phase === "draining" || status.phase === "restarting") {
    return "正在切换新版本并重启服务，完成后将自动刷新页面。";
  }
  if (status.phase === "host_upgrading") {
    return `宿主机助手正在执行升级：${hostLabel}。`;
  }
  return null;
};
