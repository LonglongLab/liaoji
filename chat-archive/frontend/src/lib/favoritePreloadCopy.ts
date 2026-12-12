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
    case "backfill":
      return "正在从聊天归档匹配…";
    case "launching_wechat":
      return "正在自动打开微信…";
    case "open_favorites":
      return "正在打开微信「收藏」…";
    case "select_media_tab":
      return "正在切到「图片与视频」…";
    case "preload_media":
      return "正在逐项加载图片与视频…";
    case "waiting_download":
      return "等待微信缓存原件…";
    case "watching":
      return "在微信里点开项目即可自动入库";
    case "resuming":
      return "正在续传…";
    default:
      return "准备中…";
  }
};

const PAUSED_REASON_COPY: Record<string, string> = {
  wechat_login_required: "已打开微信，请先登录后点击继续",
  wechat_in_tray: "微信收在系统托盘里，请先点开微信主窗口后继续",
  not_foreground: "未能置前微信窗口，点击继续重试",
  user_moved_mouse: "鼠标已移动，已暂停",
  user_switched_window: "窗口已切换，已暂停",
};

const COMPLETED_REASON_COPY: Record<string, string> = {
  all_cached: "图片与视频已全部补齐",
  all_media_cached: "图片与视频已全部补齐",
  reached_end: "已遍历到列表末尾",
  max_items_reached: "已达单次上限，可再次启动",
};

const STOPPED_REASON_COPY: Record<string, string> = {
  cancelled: "已停止",
  wechat_not_found: "未能打开微信，请确认已安装并登录电脑版微信",
  wechat_input_blocked:
    "微信主窗口未响应自动点击，请先关闭微信里的设置/弹窗或手动切到「收藏」，也可改用「边看微信边入库」",
  favorites_icon_not_found: "未识别到微信「收藏」，请切到收藏页或改用监听",
  favorites_nav_not_found: "未识别到微信「收藏」，请切到收藏页或改用监听",
  media_tab_not_found: "未定位到「图片与视频」，请保持微信窗口完整显示",
  near_destructive_label: "安全守卫已自动停手",
  watch_timeout: "监听空闲 15 分钟已自动停止",
};

export const preloadReasonCopy = (state: string, reason: string | null): string | null => {
  const key = reason ?? "";
  if (state === "paused") return PAUSED_REASON_COPY[key] ?? "可随时点击继续";
  if (state === "completed") return COMPLETED_REASON_COPY[key] ?? "本轮补齐完成";
  if (state === "stopped") return STOPPED_REASON_COPY[key] ?? "任务已停止";
  return null;
};
