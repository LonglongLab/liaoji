import { computed, onBeforeUnmount, ref, watch, type Ref } from "vue";

import type {
  FavoriteBackfillResponse,
  FavoritePreloadSession,
  FavoritePreloadSummary,
} from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import { preloadProgressPercent, recommendedPreloadAction } from "@/lib/favoritePreloadCopy";
import { apiErrorMessage } from "@/utils/errors";

export const useFavoritePreload = (
  accountId: Ref<string | null>,
  onUpdated: () => void,
) => {
  const api = useArchiveApi();

  const open = ref(false);
  const loadingSummary = ref(false);
  const summary = ref<FavoritePreloadSummary | null>(null);
  const session = ref<FavoritePreloadSession | null>(null);
  const backfillBusy = ref(false);
  const backfillReceipt = ref<FavoriteBackfillResponse | null>(null);
  const actionBusy = ref(false);
  const panelError = ref<string | null>(null);
  const terminalDismissed = ref(false);

  let pollTimer: number | null = null;
  let lastRecoveredSeen = 0;
  let lastSessionId: string | null = null;
  let pollingInFlight = false;
  const unmounted = ref(false);
  const isUnmounted = (): boolean => unmounted.value;

  const sessionForAccount = computed<FavoritePreloadSession | null>(() => {
    const current = session.value;
    if (current === null) return null;
    if (current.account_id !== null && accountId.value !== null && current.account_id !== accountId.value) {
      return null;
    }
    return current;
  });

  const isActiveSession = computed(
    () => sessionForAccount.value?.state === "running" || sessionForAccount.value?.state === "paused",
  );

  const isTerminalSession = computed(() => {
    const current = sessionForAccount.value;
    if (terminalDismissed.value || current === null) return false;
    if (current.state === "completed") return true;
    if (current.state !== "stopped") return false;
    return current.reason !== "cancelled" || current.recovered_count > 0;
  });

  const otherUncachedCount = computed(
    () =>
      (summary.value?.uncached_record_attachment_count ?? 0) +
      (summary.value?.uncached_file_attachment_count ?? 0),
  );

  const effectiveBackfillCandidates = computed(() => {
    if (backfillReceipt.value !== null && backfillReceipt.value.recovered_count === 0) {
      return 0;
    }
    return summary.value?.backfill_candidate_count ?? 0;
  });

  const manualGuides = computed(() => summary.value?.manual_guides ?? []);

  const recommendedAction = computed(() => {
    const current = summary.value;
    if (current === null) return null;
    if (effectiveBackfillCandidates.value === 0 && current.backfill_candidate_count > 0) {
      return recommendedPreloadAction({ ...current, backfill_candidate_count: 0 });
    }
    return recommendedPreloadAction(current);
  });
  const sessionProgressPercent = computed(() => preloadProgressPercent(sessionForAccount.value));

  const refreshSummary = async (): Promise<void> => {
    const acc = accountId.value;
    if (acc === null || api.getFavoritesPreloadSummary === undefined) return;
    loadingSummary.value = true;
    try {
      const next = await api.getFavoritesPreloadSummary(acc);
      if (unmounted.value || accountId.value !== acc) return;
      summary.value = next;
    } catch (error) {
      if (!unmounted.value && accountId.value === acc) {
        panelError.value = apiErrorMessage(error, "暂时无法获取未缓存收藏统计。");
      }
    } finally {
      if (!unmounted.value && accountId.value === acc) {
        loadingSummary.value = false;
      }
    }
  };

  const applySessionSnapshot = (
    next: FavoritePreloadSession,
    prevState: string,
    prevUpdated: number | null,
  ): void => {
    if (next.session_id !== lastSessionId) {
      lastSessionId = next.session_id;
      lastRecoveredSeen = next.state === "idle" ? 0 : next.recovered_count;
    }
    session.value = next;
    if (next.state !== prevState || next.updated_at !== prevUpdated) {
      terminalDismissed.value = false;
    }
    const sameAccount =
      next.account_id === null || accountId.value === null || next.account_id === accountId.value;
    const recoveredGrew = next.recovered_count > lastRecoveredSeen;
    if (recoveredGrew) lastRecoveredSeen = next.recovered_count;
    const justFinished = prevState === "running" && next.state !== "running";
    if ((recoveredGrew || justFinished) && sameAccount) {
      onUpdated();
      if (open.value) void refreshSummary();
    }
  };

  const refreshSession = async (): Promise<void> => {
    if (isUnmounted() || pollingInFlight || api.getFavoritesPreloadSession === undefined) return;
    pollingInFlight = true;
    try {
      const prevState = session.value?.state ?? "idle";
      const prevUpdated = session.value?.updated_at ?? null;
      const next = await api.getFavoritesPreloadSession();
      if (isUnmounted()) return;
      applySessionSnapshot(next, prevState, prevUpdated);
    } catch {
      // Ignore transient poll errors; explicit button actions surface errors directly.
    } finally {
      pollingInFlight = false;
    }
  };

  const clearPolling = (): void => {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const ensurePolling = (): void => {
    const state = session.value?.state;
    const shouldPoll = state === "running" || (open.value && state === "paused");
    if (!shouldPoll) {
      clearPolling();
      return;
    }
    if (pollTimer === null) {
      pollTimer = window.setInterval(() => {
        void refreshSession();
      }, 1500);
    }
  };

  watch([open, () => session.value?.state], () => {
    ensurePolling();
  });

  watch(
    accountId,
    () => {
      summary.value = null;
      backfillReceipt.value = null;
      panelError.value = null;
      terminalDismissed.value = false;
      lastRecoveredSeen = 0;
      lastSessionId = null;
      void refreshSession();
    },
    { immediate: true },
  );

  onBeforeUnmount(() => {
    unmounted.value = true;
    clearPolling();
  });

  const openPanel = async (): Promise<void> => {
    panelError.value = null;
    backfillReceipt.value = null;
    terminalDismissed.value = false;
    open.value = true;
    await Promise.all([refreshSummary(), refreshSession()]);
  };

  const closePanel = (): void => {
    open.value = false;
  };

  const onBackfill = async (): Promise<void> => {
    const acc = accountId.value;
    if (acc === null || backfillBusy.value || api.backfillFavoritesFromChat === undefined) return;
    backfillBusy.value = true;
    panelError.value = null;
    terminalDismissed.value = true;
    try {
      const res = await api.backfillFavoritesFromChat(acc);
      if (unmounted.value || accountId.value !== acc) return;
      backfillReceipt.value = res;
      if (res.recovered_count > 0) onUpdated();
      await refreshSummary();
    } catch (error) {
      if (!unmounted.value && accountId.value === acc) {
        panelError.value = apiErrorMessage(error, "回填失败，请稍后重试。");
      }
    } finally {
      if (!unmounted.value) backfillBusy.value = false;
    }
  };

  const onStart = async (): Promise<void> => {
    const acc = accountId.value;
    if (acc === null || actionBusy.value || api.startFavoritesPreload === undefined) return;
    actionBusy.value = true;
    panelError.value = null;
    terminalDismissed.value = false;
    try {
      const next = await api.startFavoritesPreload({ accountId: acc, mode: "watch_only" });
      if (unmounted.value) return;
      lastSessionId = next.session_id;
      lastRecoveredSeen = next.recovered_count;
      session.value = next;
      ensurePolling();
    } catch (error) {
      if (!unmounted.value) {
        panelError.value = apiErrorMessage(error, "无法启动目录监听，请稍后重试。");
      }
    } finally {
      if (!unmounted.value) actionBusy.value = false;
    }
  };

  const onPause = async (): Promise<void> => {
    if (actionBusy.value || api.pauseFavoritesPreload === undefined) return;
    actionBusy.value = true;
    panelError.value = null;
    try {
      session.value = await api.pauseFavoritesPreload();
    } catch (error) {
      panelError.value = apiErrorMessage(error, "暂停失败，请重试。");
    } finally {
      actionBusy.value = false;
    }
  };

  const onResume = async (): Promise<void> => {
    if (actionBusy.value || api.resumeFavoritesPreload === undefined) return;
    actionBusy.value = true;
    panelError.value = null;
    try {
      session.value = await api.resumeFavoritesPreload();
      ensurePolling();
    } catch (error) {
      panelError.value = apiErrorMessage(error, "继续失败，请重试。");
    } finally {
      actionBusy.value = false;
    }
  };

  const onStop = async (): Promise<void> => {
    if (actionBusy.value || api.stopFavoritesPreload === undefined) return;
    actionBusy.value = true;
    panelError.value = null;
    try {
      session.value = await api.stopFavoritesPreload();
      onUpdated();
      await refreshSummary();
    } catch (error) {
      panelError.value = apiErrorMessage(error, "停止失败，请重试。");
    } finally {
      actionBusy.value = false;
    }
  };

  return {
    open,
    loadingSummary,
    summary,
    session: sessionForAccount,
    backfillBusy,
    backfillReceipt,
    actionBusy,
    panelError,
    terminalDismissed,
    isActiveSession,
    isTerminalSession,
    otherUncachedCount,
    manualGuides,
    effectiveBackfillCandidates,
    recommendedAction,
    sessionProgressPercent,
    openPanel,
    closePanel,
    onBackfill,
    onStart,
    onPause,
    onResume,
    onStop,
  };
};
