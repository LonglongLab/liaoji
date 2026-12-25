<script setup lang="ts">
import { LoaderCircle, RefreshCw, Zap } from "@lucide/vue";
import AppAction from "@/components/ui/AppAction.vue";
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, ref, watch } from "vue";

import {
  ArchiveApiError,
  type AppSettings,
  type UpdateStatus,
} from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import SettingsConfirm from "@/components/SettingsConfirm.vue";
import SettingsTip from "@/components/SettingsTip.vue";
import UpdateDownloadProgressBar from "@/components/UpdateDownloadProgressBar.vue";
import { apiErrorMessage } from "@/utils/errors";
import { formatByteSize } from "@/utils/format";

// 版本与更新（PSU-2.173；2026-09 设置页重排成「应用更新」一组行；PSU-2.297 接入实时下载进度）。
// 一行版本、一个主按钮。签名、校验、可回滚版本这些（自动检查的上次/下次自 PSU-2.222 起例外地显示）
// ——校验一条不少地照做，只是不再讲给用户听；**失败了才说话**。原型与四项裁定见 designs/app-update/index.html。

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false });
const api = useArchiveApi();
const queryClient = useQueryClient();
const settingsQuery = useQuery({
  queryKey: ["app-settings"] as const,
  queryFn: (): Promise<AppSettings> => api.getAppSettings(),
});
const busyAction = ref<"setting" | "check" | "download" | "restart" | "rollback" | null>(null);
const backendDownloading = ref(false);
const backendChecking = ref(false);
const statusPollInterval = computed<number | false>(() => {
  if (busyAction.value === "download" || backendDownloading.value) return 500;
  if (backendChecking.value) return 2_000;
  return false;
});
const updateQuery = useQuery({
  queryKey: ["update-status"] as const,
  queryFn: (): Promise<UpdateStatus> => api.getUpdateStatus(),
  refetchInterval: statusPollInterval,
});
const actionError = ref<string | null>(null);
const lastFailedAction = ref<"setting" | "check" | "download" | "restart" | "rollback" | null>(null);
const rollbackConfirming = ref(false);
// 「重启并安装」被接受之后，这一页马上就会随窗口一起关掉。
const restarting = ref(false);

const status = computed(() => updateQuery.data.value);
const configured = computed(() => status.value?.configured === true);
const activeDownload = computed(() => status.value?.download_progress ?? null);
const isDownloading = computed(() => busyAction.value === "download" || activeDownload.value !== null);
const controlsBusy = computed(() => busyAction.value !== null || isDownloading.value);

watch(
  status,
  (next) => {
    backendDownloading.value = next?.download_progress != null;
    backendChecking.value = next?.check_phase === "checking";
  },
  { immediate: true },
);

// 下载好、等着装的那一版：升级是它，回滚也是它（回滚把上一版排成待装）。
const stagedVersion = computed(() => {
  const value = status.value;
  if (value?.staged_version != null) return value.staged_version;
  if (value === undefined || !value.pending_restart || value.active_version === null) {
    return null;
  }
  return value.active_version === value.current_version ? null : value.active_version;
});
const offeredVersion = computed(() => {
  const value = status.value;
  if (value === undefined || stagedVersion.value !== null) return null;
  const available = value.available_version;
  return available === null || available === value.current_version ? null : available;
});
const downloadingVersion = computed(() => activeDownload.value?.version ?? offeredVersion.value);
// 上次检查成功、而且什么都没发现——这时候「已是最新」才是真话。
const knownLatest = computed(() => {
  const value = status.value;
  return (
    value !== undefined &&
    value.checked_at !== null &&
    value.last_error_code === null &&
    value.manifest_state !== "stale" && value.manifest_state !== "clock_skew" &&
    value.fallback == null &&
    offeredVersion.value === null &&
    stagedVersion.value === null
  );
});
// 待装的那一版比当前旧＝回滚。不能拿 previous_version 判：升级与回滚之后
// 它都等于当前版本（后端把「切换前那一版」记在那儿）。
const versionParts = (value: string): number[] =>
  value.split(/[.+-]/).map((part) => Number.parseInt(part, 10) || 0);
const isOlder = (candidate: string, reference: string): boolean => {
  const left = versionParts(candidate);
  const right = versionParts(reference);
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const difference = (left[index] ?? 0) - (right[index] ?? 0);
    if (difference !== 0) return difference < 0;
  }
  return false;
};
const isRollback = computed(() => {
  const value = status.value;
  const staged = stagedVersion.value;
  return value !== undefined && staged !== null && isOlder(staged, value.current_version);
});

// 后端只回稳定错误码，不回句子（URL 与本机路径一个字都不出现在更新状态里）。
// 这里的话只说用户能做什么；认不得的码原样显示——一个陌生的码也比沉默有用。
const UPDATE_ERRORS: Readonly<Record<string, string>> = {
  UPDATE_UNAVAILABLE: "没能连上更新服务器，网络恢复后再试一次。",
  UPDATE_MANIFEST_INVALID: "取到的更新信息不对，已经忽略。稍后再试一次。",
  UPDATE_SIGNATURE_INVALID: "下载的新版本没通过安全检查，已经丢弃，没有安装。",
  UPDATE_PACKAGE_INVALID: "下载的新版本文件不完整，已经丢弃，没有安装。",
  UPDATE_INSTALL_LOCATION_REQUIRED: "请先将聊册拖到“应用程序”，从那里重新打开后再下载更新。",
  UPDATE_INSTALL_PERMISSION_REQUIRED: "当前安装位置不可写。请使用可写的应用程序目录安装聊册，再重新打开并更新。",
  UPDATE_INSTALL_FAILED: "上次安装没有成功，当前版本没有变。可以再装一次。",
  // 版本号换上了、有文件没换上（安装器装完核对出来的）。这里没有「再装一次」可点，
  // 所以不说那句；下一版更新会把所有文件整个重写一遍。
  UPDATE_INSTALL_INCOMPLETE: "上次更新没有装完整，有文件没换上，聊册可能有地方不正常。下一次更新会把它补全。",
  UPDATE_STATE_INVALID: "本机的更新记录出了问题，已停止更新。",
};
const lastError = computed(() => {
  const code = status.value?.last_error_code ?? null;
  if (code === null) return null;
  return UPDATE_ERRORS[code] ?? `上次更新没有完成（${code}）。`;
});
const showLastError = computed(() => lastError.value !== null && !restarting.value);
const actionErrorMatchesLast = computed(
  () =>
    showLastError.value &&
    actionError.value !== null &&
    !rollbackConfirming.value &&
    actionError.value === lastError.value,
);
const DOWNLOAD_FAILURE_CODES = new Set([
  "UPDATE_SIGNATURE_INVALID",
  "UPDATE_PACKAGE_INVALID",
  "UPDATE_INSTALL_LOCATION_REQUIRED",
  "UPDATE_INSTALL_PERMISSION_REQUIRED",
]);
const showRetryDownload = computed(
  () =>
    status.value?.update_kind !== "unavailable" &&
    (lastFailedAction.value === "download" ||
      (lastFailedAction.value === null &&
        status.value?.last_error_code != null &&
        DOWNLOAD_FAILURE_CODES.has(status.value.last_error_code))),
);
const showActionError = computed(
  () =>
    actionError.value !== null &&
    !rollbackConfirming.value &&
    !actionErrorMatchesLast.value,
);

const autoUpdateEnabled = computed(
  () => settingsQuery.data.value?.auto_update_enabled === true,
);

// 自动检查的节奏（PSU-2.222）。以前只在打开时查一次，查失败了也没人知道。
// 常驻只说必要的两件事（正在查、没连上）；上次/下次收进「?」里按需看。
// 后端给的是 Unix 秒。
const clock = (seconds: number | null | undefined): string | null => {
  if (seconds === null || seconds === undefined) return null;
  const at = new Date(seconds * 1000);
  if (Number.isNaN(at.getTime())) return null;
  const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  const today = new Date();
  return at.toDateString() === today.toDateString()
    ? time
    : `${String(at.getMonth() + 1)}月${String(at.getDate())}日 ${time}`;
};
const autoCheckActive = computed((): UpdateStatus | null => {
  const value = status.value;
  if (value === undefined || !configured.value || !autoUpdateEnabled.value) return null;
  if (value.check_phase === undefined || value.check_phase === "disabled") return null;
  return value;
});
const isAutoChecking = computed(() => autoCheckActive.value?.check_phase === "checking");
const isChecking = computed(() => busyAction.value === "check" || isAutoChecking.value);
const autoCheckFailureText = computed((): string | null => {
  const value = autoCheckActive.value;
  if (value === null) return null;
  if ((value.consecutive_check_failures ?? 0) > 0) {
    const next = clock(value.next_check_at);
    return next === null ? "上次检查没连上" : `上次检查没连上 · 约 ${next} 重试`;
  }
  return null;
});
const autoCheckSchedule = computed((): string | null => {
  const value = autoCheckActive.value;
  if (value === null || value.check_phase !== "idle") return null;
  if ((value.consecutive_check_failures ?? 0) > 0) return null;
  const next = clock(value.next_check_at);
  if (next === null) return null;
  const last = clock(value.last_check_attempt_at);
  return last === null ? `下次约 ${next} 自动检查。` : `上次 ${last} 检查，下次约 ${next}。`;
});

const errorText = (error: Error | null, fallback: string): string | null => {
  if (error === null) return null;
  return apiErrorMessage(error, fallback);
};
const loadError = computed(
  () =>
    errorText(settingsQuery.error.value, "暂时无法读取更新设置。") ??
    errorText(updateQuery.error.value, "暂时无法读取更新状态。"),
);

const remember = (next: UpdateStatus): void => {
  queryClient.setQueryData(["update-status"], next);
};

const run = async (
  action: NonNullable<typeof busyAction.value>,
  work: () => Promise<void>,
  fallback: string,
): Promise<void> => {
  busyAction.value = action;
  actionError.value = null;
  lastFailedAction.value = null;
  try {
    await work();
  } catch (error: unknown) {
    lastFailedAction.value = action;
    actionError.value = error instanceof ArchiveApiError
      ? (UPDATE_ERRORS[error.code] ?? error.message) : fallback;
  } finally {
    busyAction.value = null;
  }
};

const toggleAutomaticUpdates = async (event: Event): Promise<void> => {
  const input = event.currentTarget;
  const settings = settingsQuery.data.value;
  if (!(input instanceof HTMLInputElement) || settings === undefined) return;
  await run(
    "setting",
    async () => {
      try {
        const saved = await api.updateAppSettings(
          settings.media_cache_quota_bytes,
          input.checked,
          settings.sticker_fetch_enabled,
        );
        queryClient.setQueryData(["app-settings"], saved);
      } catch (error: unknown) {
        input.checked = settings.auto_update_enabled;
        throw error;
      }
    },
    "暂时无法保存这个设置。",
  );
};

const checkForUpdates = (): Promise<void> =>
  run(
    "check",
    async () => {
      try {
        remember(await api.checkForUpdates());
      } catch (error: unknown) {
        // Failed checks still update freshness/channel state in the backend.
        // Read that state immediately so an expired manifest cannot look current.
        try { remember(await api.getUpdateStatus()); } catch { /* keep the original error */ }
        throw error;
      }
    },
    "暂时无法检查更新。",
  );

const clearCachedDownloadProgress = (): void => {
  const cached = queryClient.getQueryData<UpdateStatus>(["update-status"]);
  if (cached?.download_progress != null) {
    remember({ ...cached, download_progress: null });
  }
};

const download = (): Promise<void> => {
  const version = offeredVersion.value;
  if (version === null) return Promise.resolve();
  return run(
    "download",
    async () => {
      try {
        remember(await api.applyUpdate(version));
      } catch (error: unknown) {
        clearCachedDownloadProgress();
        try { remember(await api.getUpdateStatus()); } catch { /* keep the original error */ }
        throw error;
      }
    },
    "下载没有成功，当前版本没有变。",
  );
};

const restartAndInstall = (): Promise<void> => {
  const version = stagedVersion.value;
  if (version === null) return Promise.resolve();
  return run(
    "restart",
    async () => {
      await api.installUpdateNow(version);
      restarting.value = true;
    },
    "暂时无法重启。退出聊册时新版本也会自动安装。",
  );
};

const rollback = (): Promise<void> =>
  run(
    "rollback",
    async () => {
      remember(await api.rollbackUpdate());
      rollbackConfirming.value = false;
    },
    "暂时无法回到上一版本。",
  );

const togglePreview = (event: Event): Promise<void> => {
  const input = event.currentTarget;
  if (!(input instanceof HTMLInputElement)) return Promise.resolve();
  return run("setting", async () => {
    try {
      remember(await api.setUpdateChannel(input.checked ? "preview" : "stable"));
    } catch (error: unknown) {
      try { remember(await api.getUpdateStatus()); } catch { /* keep the original error */ }
      throw error;
    }
  }, "渠道已保存，暂时无法检查新版本。请稍后重试。");
};
const postpone = (): Promise<void> => run("setting", async () => {
  const version = stagedVersion.value ?? offeredVersion.value;
  if (version !== null) remember(await api.postponeUpdateReminder(version));
}, "暂时无法暂停提醒。");
const quick = computed(() => status.value?.update_kind === "quick");
const metadataUnavailable = computed(() => status.value?.manifest_state === "stale" ||
  status.value?.manifest_state === "clock_skew");
const snoozed = computed(() => {
  const value = status.value;
  const version = stagedVersion.value ?? offeredVersion.value;
  if (value === undefined || version === null) return false;
  if ((value.postponed_until ?? 0) <= Date.now()) return false;
  return value.postponed_version == null || value.postponed_version === version;
});
const offerSizeCompact = computed(() =>
  status.value?.offer_size == null
    ? ""
    : (formatByteSize(status.value.offer_size, { minUnit: "MB", maxUnit: "MB" }) ?? "0.0 MB"),
);
const targetVersion = computed(
  () => (isDownloading.value ? downloadingVersion.value : null) ?? stagedVersion.value ?? offeredVersion.value,
);
const hasRuntimeInfo = computed(() => status.value?.runtime_id != null);
const hasScheduleInfo = computed(() => autoCheckSchedule.value !== null && !restarting.value);
const hasInstallInfo = computed(
  () => stagedVersion.value !== null && !restarting.value && !quick.value,
);
const hasInfoTip = computed(
  () => hasRuntimeInfo.value || hasScheduleInfo.value || hasInstallInfo.value,
);
const infoTipLabel = computed(() => {
  if (hasScheduleInfo.value) return "自动检查与运行环境";
  if (hasRuntimeInfo.value) return "运行环境信息";
  return "安装说明";
});
const rowStacked = computed(
  () =>
    offeredVersion.value !== null ||
    stagedVersion.value !== null ||
    isDownloading.value ||
    metadataUnavailable.value,
);
</script>


<template>
  <section
    :id="props.embedded ? undefined : 'updates'"
    class="settings-group update-management"
  >
    <h3
      v-if="!props.embedded"
      class="settings-group-title"
    >
      应用更新
    </h3>
    <p
      v-if="updateQuery.isLoading.value || settingsQuery.isLoading.value"
      class="settings-muted"
    >
      正在读取……
    </p>
    <div
      v-else-if="loadError !== null"
      class="settings-banner is-danger"
      role="alert"
    >
      <div class="settings-banner-main">
        <strong>读不到更新状态</strong>
        <p>{{ loadError }}</p>
      </div>
      <div class="settings-banner-actions">
        <AppAction
          class="button secondary"
          variant="secondary"
          type="button"
          @click="settingsQuery.refetch(); updateQuery.refetch()"
        >
          重新加载
        </AppAction>
      </div>
    </div>
    <div
      v-else-if="status !== undefined && settingsQuery.data.value !== undefined"
      class="settings-list"
      data-testid="update-card"
    >
      <div
        class="settings-row update-status-row"
        :class="{ 'is-stacked': rowStacked }"
      >
        <div class="settings-row-main">
          <div class="settings-row-title update-title-line">
            <span class="update-version-flow">
              <span>聊册 <span data-testid="current-version">{{ status.current_version }}</span></span>
              <template v-if="targetVersion !== null && !restarting">
                <span
                  class="update-version-arrow"
                  aria-hidden="true"
                >→</span>
                <span
                  class="update-version-target"
                  :class="{
                    'is-ready': stagedVersion !== null && !isDownloading && !isRollback,
                    'is-offer': stagedVersion === null && !isDownloading,
                    'is-rollback': stagedVersion !== null && !isDownloading && isRollback,
                  }"
                  data-testid="target-version"
                >{{ targetVersion }}</span>
              </template>
            </span>
            <span
              v-if="stagedVersion !== null && !restarting && status.staged_channel === 'preview'"
              class="update-meta-chip"
            >测试版</span>
            <span
              v-if="stagedVersion === null && !isDownloading && offeredVersion !== null && !restarting && status.update_kind != null"
              class="update-meta-chip"
              :class="{ 'is-warn': status.update_kind === 'unavailable' }"
              :title="quick ? (offerSizeCompact ? `快速热更新，约 ${offerSizeCompact}` : '快速热更新') : status.update_kind === 'unavailable' ? '此版本需要完整安装包，尚未提供' : '完整安装包'"
              data-testid="update-kind-chip"
            >
              <Zap
                v-if="quick"
                :size="12"
                :stroke-width="2.1"
                aria-hidden="true"
              />
              <span>{{ quick ? (offerSizeCompact || "快速更新") : status.update_kind === "unavailable" ? "暂缺安装包" : (offerSizeCompact ? `安装包 ${offerSizeCompact}` : "安装包") }}</span>
            </span>
            <span
              v-if="restarting"
              class="update-restarting-inline"
              role="status"
              data-testid="update-restarting"
            >
              <LoaderCircle
                class="update-spin"
                :size="13"
                :stroke-width="2.2"
                aria-hidden="true"
              />
              <span>{{ quick ? "正在重启聊册…" : "正在打开安装窗口…" }}</span>
            </span>
            <span
              v-else-if="stagedVersion !== null && !isDownloading"
              class="settings-pill is-ok"
              role="status"
              data-testid="update-ready"
            >{{ isRollback ? "待回退" : "已就绪" }}</span>
            <span
              v-else-if="knownLatest && !isDownloading"
              class="settings-pill is-ok"
              role="status"
              data-testid="update-latest"
            >已是最新</span>
            <SettingsTip
              v-if="hasInfoTip"
              symbol="i"
              :label="infoTipLabel"
            >
              <span
                v-if="status.runtime_id != null"
                class="settings-tip-line"
                data-testid="runtime-identity"
              >运行环境：{{ status.platform === "macos-arm64" ? "macOS" : "Windows" }} · 底座 <code>{{ status.runtime_id.slice(0, 8) }}</code></span>
              <span
                v-if="autoCheckSchedule !== null && !restarting"
                class="settings-tip-line"
                data-testid="update-auto-check-schedule"
              >{{ autoCheckSchedule }}</span>
              <span
                v-if="autoCheckSchedule !== null && !restarting"
                class="settings-tip-line"
              >开着聊册时每 30 分钟左右自动检查，网络恢复或回到窗口时会补查。</span>
              <span
                v-if="stagedVersion !== null && !restarting && !quick"
                class="settings-tip-line"
              >安装大约 1 分钟，期间会显示安装进度。</span>
            </SettingsTip>
          </div>
          <div
            v-if="!configured"
            class="settings-row-sub"
          >
            这份聊册没有配置更新来源，无法在应用内更新。
          </div>
          <p
            v-if="metadataUnavailable"
            class="notice-warn"
            role="status"
          >
            {{ status.manifest_state === "stale" ? "更新信息已过期，暂时无法确认是否有新版本。你仍可正常使用聊册。" : "系统时间异常，暂时无法确认更新信息。请校准时间后重试。" }}
          </p>
          <p
            v-if="offeredVersion !== null && !isDownloading && !restarting && status.update_kind === 'unavailable'"
            class="notice-warn"
            role="status"
            data-testid="update-unavailable-notice"
          >
            此版本需要完整安装包，尚未提供。
          </p>
          <p
            v-if="status.fallback != null"
            class="notice-warn"
            role="status"
          >
            新版本启动失败，已回到 {{ status.current_version }}。
          </p>
          <div
            v-if="autoCheckFailureText !== null && !restarting"
            class="settings-row-sub"
            data-testid="update-auto-check"
          >
            {{ autoCheckFailureText }}
          </div>
          <UpdateDownloadProgressBar
            v-if="isDownloading && !restarting"
            inline
            :progress="activeDownload"
            :version="downloadingVersion"
            bar-test-id="update-downloading"
          />
        </div>
        <div
          v-if="!restarting && !isDownloading"
          class="settings-row-trail"
        >
          <AppAction
            v-if="stagedVersion !== null"
            data-feedback-action="重启并安装"
            class="button primary"
            variant="primary"
            type="button"
            data-testid="restart-install"
            :disabled="controlsBusy || metadataUnavailable"
            @click="restartAndInstall"
          >
            {{
              busyAction === "restart"
                ? "正在准备重启…"
                : isRollback
                  ? `重启并回到 ${stagedVersion}`
                  : quick ? "立即重启更新" : `重启并安装 ${stagedVersion}`
            }}
          </AppAction>
          <AppAction
            v-else-if="offeredVersion !== null"
            data-feedback-action="下载更新"
            class="button primary"
            variant="primary"
            type="button"
            data-testid="download-update"
            :disabled="!configured || controlsBusy || metadataUnavailable || status.update_kind === 'unavailable'"
            @click="download"
          >
            {{ showRetryDownload ? "重试下载" : `更新到 ${offeredVersion}` }}
          </AppAction>
          <AppAction
            v-else
            data-feedback-action="检查更新"
            class="button secondary"
            variant="secondary"
            type="button"
            data-testid="check-update"
            :aria-busy="isChecking"
            :disabled="!configured || controlsBusy || isAutoChecking"
            @click="checkForUpdates"
          >
            <RefreshCw
              v-if="isChecking"
              class="update-spin"
              :size="13"
              :stroke-width="2"
              aria-hidden="true"
            />
            <span>{{ isChecking ? "检查中…" : "检查更新" }}</span>
          </AppAction>
          <AppAction
            v-if="status.channel != null && (offeredVersion !== null || stagedVersion !== null) && !snoozed"
            class="text-action"
            type="button"
            :disabled="controlsBusy"
            @click="postpone"
          >
            以后再说
          </AppAction>
          <span
            v-else-if="status.channel != null && (offeredVersion !== null || stagedVersion !== null) && snoozed"
            class="update-snoozed-badge"
            role="status"
            aria-label="已暂缓 24 小时，期间不再提醒这个版本"
            data-testid="update-snoozed"
            title="24 小时内不再提醒这个版本"
          >已暂缓 24h</span>
          <AppAction
            v-if="status.channel != null && (offeredVersion !== null || stagedVersion !== null)"
            class="button secondary update-icon-btn"
            variant="secondary"
            type="button"
            aria-label="重新检查"
            title="重新检查"
            data-testid="recheck-update"
            :aria-busy="isChecking"
            :disabled="!configured || controlsBusy || isAutoChecking"
            @click="checkForUpdates"
          >
            <RefreshCw
              :class="{ 'update-spin': isChecking }"
              :size="14"
              :stroke-width="2"
              aria-hidden="true"
            />
          </AppAction>
        </div>
      </div>

      <div
        v-if="showLastError || showActionError"
        class="settings-row-extra"
      >
        <p
          v-if="showLastError"
          class="notice-warn"
          data-testid="update-last-error"
          :role="actionErrorMatchesLast ? 'alert' : 'status'"
        >
          {{ lastError }}
        </p>
        <p
          v-if="showActionError"
          class="notice-warn"
          role="alert"
        >
          {{ actionError }}
        </p>
      </div>

      <div class="settings-row">
        <div class="settings-row-main">
          <div class="settings-row-title">
            <label for="update-auto-check">有新版本时提醒我</label>
            <SettingsTip label="提醒说明">
              开着时，聊册每次启动会自动去更新服务器看一眼；关着时，只在你点「检查更新」时才去看。
              只问有没有新版本，不带任何聊天内容。
            </SettingsTip>
          </div>
        </div>
        <div class="settings-row-trail">
          <input
            id="update-auto-check"
            class="settings-switch"
            type="checkbox"
            data-testid="auto-update"
            :checked="autoUpdateEnabled"
            :disabled="!configured || controlsBusy"
            @change="toggleAutomaticUpdates"
          >
        </div>
      </div>

      <div
        v-if="status.channel != null"
        class="settings-row"
      >
        <div class="settings-row-main">
          <div class="settings-row-title">
            <label for="update-preview">接收测试版</label>
            <SettingsTip label="测试版说明">
              同时接收正式版和测试版，优先更新到更高版本。测试版可能不稳定；关闭后不会降级。
            </SettingsTip>
          </div>
        </div>
        <div class="settings-row-trail">
          <input
            id="update-preview"
            class="settings-switch"
            type="checkbox"
            :checked="status.channel === 'preview'"
            :disabled="controlsBusy"
            @change="togglePreview"
          >
        </div>
      </div>
      <details
        v-if="status.channel != null && stagedVersion === null && !restarting"
        class="update-rollback-details"
      >
        <summary class="settings-row">
          回到上一版本
        </summary>
        <div class="settings-row-extra">
          <p
            v-if="status.rollback_blocked_reason != null"
            class="settings-row-sub"
            role="status"
          >
            当前数据与上一版本不兼容，暂时无法回退。
          </p>
          <div
            v-else-if="status.previous_version != null"
            class="update-rollback-content"
          >
            <div class="settings-row-main">
              <div class="settings-row-sub update-rollback-version">
                <span>{{ status.previous_version }}</span>
                <span class="update-meta-chip">本机备份</span>
              </div>
            </div>
            <AppAction
              class="text-action"
              type="button"
              data-testid="open-rollback"
              :disabled="controlsBusy"
              @click="actionError = null; rollbackConfirming = true"
            >
              回退…
            </AppAction>
          </div>
          <p
            v-else
            class="settings-row-sub"
          >
            暂无可回退的版本。
          </p>
        </div>
      </details>

      <div
        v-if="status.channel == null && status.previous_version !== null && stagedVersion === null && !restarting"
        class="settings-row"
      >
        <div class="settings-row-main">
          <div class="settings-row-title">
            回到上一版本
          </div>
          <div class="settings-row-sub update-rollback-version">
            <span>{{ status.previous_version }}</span>
            <span class="update-meta-chip">本机备份</span>
          </div>
        </div>
        <div class="settings-row-trail">
          <AppAction
            class="text-action"
            type="button"
            data-testid="open-rollback"
            :disabled="controlsBusy"
            @click="actionError = null; rollbackConfirming = true"
          >
            回退…
          </AppAction>
        </div>
      </div>
    </div>

    <SettingsConfirm
      v-if="rollbackConfirming && status !== undefined && status.previous_version !== null"
      :title="`回到 ${status.previous_version}？`"
      @close="rollbackConfirming = false"
    >
      <ul>
        <li>用的是本机留着且与当前数据兼容的版本</li>
        <li>确认后需要重启才会装回去</li>
      </ul>
      <p
        v-if="actionError !== null"
        class="notice-warn"
        role="alert"
      >
        {{ actionError }}
      </p>
      <template #actions>
        <AppAction
          class="button quiet"
          variant="quiet"
          type="button"
          :disabled="busyAction !== null"
          @click="rollbackConfirming = false"
        >
          取消
        </AppAction>
        <AppAction
          class="button danger"
          variant="quiet"
          type="button"
          data-testid="confirm-rollback"
          :disabled="busyAction !== null"
          @click="rollback"
        >
          {{ busyAction === "rollback" ? "正在准备…" : `回到 ${status.previous_version}` }}
        </AppAction>
      </template>
    </SettingsConfirm>
  </section>
</template>

<style scoped>
.update-title-line {
  flex-wrap: wrap;
  gap: 6px 8px;
}

.update-version-flow {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-variant-numeric: tabular-nums;
}

.update-version-arrow {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.update-version-target {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--safe-bg);
  color: var(--accent-ink);
  font-size: 12.5px;
  font-weight: 700;
}

.update-version-target.is-offer {
  background: var(--amber-bg);
  color: var(--amber-text);
}

.update-version-target.is-rollback {
  background: var(--surface-sunken);
  color: var(--ink-soft);
}

.update-meta-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 7px;
  border-radius: 6px;
  background: var(--surface-sunken);
  color: var(--ink-soft);
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.update-meta-chip.is-warn {
  background: var(--amber-bg);
  color: var(--amber-text);
}

.update-restarting-inline {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--accent-ink);
  font-size: 12.5px;
  font-weight: 600;
}

.update-snoozed-badge {
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 600;
}

.update-icon-btn {
  min-width: 44px;
  min-height: 44px;
  padding: 0;
}

@media (pointer: coarse) {
  .update-icon-btn {
    min-width: 48px;
    min-height: 48px;
  }
}

.update-spin {
  flex: none;
  animation: update-panel-spin 0.9s linear infinite;
}

.update-rollback-version {
  margin-top: 0;
  gap: 6px;
}

.update-status-row.is-stacked {
  flex-direction: column;
  align-items: stretch;
  gap: 12px;
}

.update-status-row.is-stacked .settings-row-trail {
  justify-content: flex-start;
}

.update-rollback-details > summary {
  min-height: 44px;
  border-radius: inherit;
  color: var(--ink-faint);
  font-size: 12.5px;
  list-style: none;
  cursor: pointer;
}

.update-rollback-details > summary::-webkit-details-marker {
  display: none;
}

.update-rollback-details > summary::after {
  content: "";
  width: 7px;
  height: 7px;
  flex: none;
  margin-left: auto;
  margin-right: 3px;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: rotate(-45deg);
}

.update-rollback-details[open] > summary::after {
  transform: rotate(45deg);
}

.update-rollback-details > summary:hover {
  background: var(--surface-sunken);
}

.update-rollback-details > summary:focus-visible {
  outline-offset: -3px;
}

.update-rollback-details > .settings-row-extra {
  padding-top: 0;
}

.update-rollback-content {
  display: flex;
  align-items: center;
  gap: 14px;
}

@keyframes update-panel-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .update-spin {
    animation-duration: 3s;
  }
}

@media (max-width: 47.99rem) {
  .update-status-row {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
  }

  .update-status-row .settings-row-trail {
    justify-content: flex-start;
  }

  .update-icon-btn {
    min-width: 44px;
    min-height: 44px;
  }
}
</style>
