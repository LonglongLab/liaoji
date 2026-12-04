import type { UpdateDownloadProgress } from "@/api/archiveApi";
import { formatBytes } from "@/utils/format";

export interface UpdateDownloadViewModel {
  determinate: boolean;
  percent: number | null;
  phaseLabel: string;
  bytesText: string | null;
  networkText: string | null;
  stalled: boolean;
  buttonLabel: string;
  ariaValueText: string;
}

const A_DAY_SECONDS = 24 * 60 * 60;

export const formatTransferSpeed = (bytesPerSec: number | null | undefined): string | null => {
  if (bytesPerSec == null || !Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return null;
  if (bytesPerSec < 1024) return `${String(Math.round(bytesPerSec))} B/s`;
  if (bytesPerSec < 1024 * 1024) {
    const kb = bytesPerSec / 1024;
    return `${kb.toFixed(kb >= 100 ? 0 : 1)} KB/s`;
  }
  const mb = bytesPerSec / (1024 * 1024);
  return `${mb.toFixed(mb >= 100 ? 0 : 1)} MB/s`;
};

export const formatRemainingTime = (seconds: number | null | undefined): string | null => {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return null;
  if (seconds >= A_DAY_SECONDS) return "约剩超过 1 天";
  if (seconds < 60) return `约剩 ${String(Math.max(1, Math.round(seconds)))} 秒`;
  const totalMinutes = Math.ceil(seconds / 60);
  if (totalMinutes < 60) return `约剩 ${String(totalMinutes)} 分钟`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes === 0
    ? `约剩 ${String(hours)} 小时`
    : `约剩 ${String(hours)} 小时 ${String(minutes)} 分钟`;
};

export const formatDownloadedBytes = (
  downloadedBytes: number,
  totalBytes: number | null | undefined,
): string | null => {
  const safeDownloaded = Number.isFinite(downloadedBytes) ? Math.max(0, downloadedBytes) : 0;
  if (totalBytes != null && Number.isFinite(totalBytes) && totalBytes > 0) {
    const clamped = Math.min(safeDownloaded, totalBytes);
    return `${formatBytes(clamped)} / ${formatBytes(totalBytes)}`;
  }
  if (safeDownloaded > 0) {
    return `已下载 ${formatBytes(safeDownloaded)}`;
  }
  return null;
};

const describeDownloading = (
  progress: UpdateDownloadProgress,
  target: string | null,
): UpdateDownloadViewModel => {
  const total = progress.total_bytes ?? null;
  const hasTotal = total !== null && Number.isFinite(total) && total > 0;
  const safeDownloaded = Number.isFinite(progress.downloaded_bytes)
    ? Math.max(0, progress.downloaded_bytes)
    : 0;
  const percent = hasTotal
    ? Math.max(0, Math.min(100, Math.round((Math.min(safeDownloaded, total) / total) * 100)))
    : null;
  const stalled = progress.stalled === true;
  const phaseLabel = target ? `正在下载 ${target}` : "正在下载更新";
  const bytesText = formatDownloadedBytes(safeDownloaded, total);
  const speedText = formatTransferSpeed(progress.speed_bytes_per_sec);
  const etaText = formatRemainingTime(progress.eta_seconds);
  const networkText = stalled
    ? "网络较慢，正在等待数据…"
    : speedText !== null
      ? etaText !== null
        ? `${speedText} · ${etaText}`
        : speedText
      : null;
  const buttonLabel = percent !== null ? `正在下载 ${String(percent)}%` : "正在下载…";
  const ariaValueText = [
    phaseLabel,
    percent !== null ? `${String(percent)}%` : null,
    bytesText,
    networkText,
  ]
    .filter(Boolean)
    .join("，");

  return {
    determinate: hasTotal,
    percent,
    phaseLabel,
    bytesText,
    networkText,
    stalled,
    buttonLabel,
    ariaValueText,
  };
};

export const describeUpdateDownload = (
  progress: UpdateDownloadProgress | null | undefined,
  version: string | null = null,
): UpdateDownloadViewModel => {
  if (progress == null) {
    return {
      determinate: false,
      percent: null,
      phaseLabel: "正在连接更新服务器…",
      bytesText: null,
      networkText: null,
      stalled: false,
      buttonLabel: "正在下载…",
      ariaValueText: "正在连接更新服务器…",
    };
  }

  const target = progress.version || version;

  if (progress.phase === "connecting") {
    const stalled = progress.stalled === true;
    const phaseLabel = stalled
      ? "正在连接更新服务器，当前网络较慢…"
      : "正在连接更新服务器…";
    const total = progress.total_bytes;
    const bytesText =
      total != null && Number.isFinite(total) && total > 0 ? `共 ${formatBytes(total)}` : null;
    return {
      determinate: false,
      percent: null,
      phaseLabel,
      bytesText,
      networkText: null,
      stalled,
      buttonLabel: "正在连接…",
      ariaValueText: [phaseLabel, bytesText].filter(Boolean).join("，"),
    };
  }

  if (progress.phase === "verifying") {
    const phaseLabel = "下载完成，正在准备更新…";
    const total = progress.total_bytes;
    const bytesText = formatDownloadedBytes(total ?? progress.downloaded_bytes, total);
    return {
      determinate: true,
      percent: 100,
      phaseLabel,
      bytesText,
      networkText: null,
      stalled: false,
      buttonLabel: "正在准备…",
      ariaValueText: phaseLabel,
    };
  }

  return describeDownloading(progress, target);
};
