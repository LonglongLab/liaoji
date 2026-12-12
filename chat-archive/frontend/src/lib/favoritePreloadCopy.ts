import type { FavoritePreloadSession, FavoritePreloadSummary } from "@/api/archiveApi";

export type PreloadRecommendedAction = "backfill" | "watch_only" | null;

export const recommendedPreloadAction = (
  summary: FavoritePreloadSummary | null,
): PreloadRecommendedAction => {
  if (summary === null || summary.uncached_attachment_count === 0) return null;
  if (summary.backfill_candidate_count > 0) return "backfill";
  return "watch_only";
};

export const preloadProgressPercent = (session: FavoritePreloadSession | null): number | null => {
  if (session === null) return null;
  const total = Math.max(
    session.initial_uncached_count,
    session.recovered_count + session.remaining_uncached_count,
  );
  if (total <= 0) return null;
  return Math.min(100, Math.max(0, Math.round((session.recovered_count / total) * 100)));
};

export const preloadStepCopy = (step: string | null): string => {
  switch (step) {
    case "watching":
      return "在微信里按下方位置点开即可自动入库";
    case "resuming":
      return "正在恢复监听…";
    default:
      return "监听准备中…";
  }
};

const PAUSED_REASON_COPY: Record<string, string> = {
  user_paused: "监听已暂停，可随时点击继续",
};

const COMPLETED_REASON_COPY: Record<string, string> = {
  all_cached: "待补齐收藏原件已全部入库",
};

const STOPPED_REASON_COPY: Record<string, string> = {
  cancelled: "已停止监听",
  watch_timeout: "监听空闲 15 分钟已自动停止",
  crashed: "监听异常中断，请重试",
};

export const preloadReasonCopy = (state: string, reason: string | null): string | null => {
  const key = reason ?? "";
  if (state === "paused") return PAUSED_REASON_COPY[key] ?? "可随时点击继续";
  if (state === "completed") return COMPLETED_REASON_COPY[key] ?? "本轮补齐完成";
  if (state === "stopped") return STOPPED_REASON_COPY[key] ?? "任务已停止";
  return null;
};
