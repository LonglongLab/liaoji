<script setup lang="ts">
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
const autoCheckText = computed((): string | null => {
  const value = autoCheckActive.value;
  if (value === null) return null;
  if (value.check_phase === "checking") return "正在自动检查…";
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
  try {
    await work();
  } catch (error: unknown) {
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
const snoozed = computed(() => (status.value?.postponed_until ?? 0) > Date.now());
const offerSize = computed(() => status.value?.offer_size == null ? "" :
  `，约 ${formatByteSize(status.value.offer_size, { minUnit: "MB", maxUnit: "MB" }) ?? "0.0 MB"}`);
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
        :class="{ 'is-stacked': offeredVersion !== null || stagedVersion !== null || metadataUnavailable }"
      >
        <div class="settings-row-main">
          <div class="settings-row-title">
            <span>聊册 <span data-testid="current-version">{{ status.current_version }}</span></span>
            <SettingsTip
              v-if="stagedVersion !== null && !restarting && !quick"
              label="安装说明"
            >
              安装大约 1 分钟，期间会显示安装进度。
            </SettingsTip>
            <SettingsTip
              v-else-if="autoCheckSchedule !== null && !restarting"
              label="自动检查"
            >
              <span data-testid="update-auto-check-schedule">{{ autoCheckSchedule }}</span>
              开着聊册时每 30 分钟左右查一次，网络恢复或回到窗口时会补查。
            </SettingsTip>
          </div>
          <div class="settings-row-sub">
            <span
              v-if="restarting"
              role="status"
              data-testid="update-restarting"
            >{{ quick ? "正在重启聊册……" : "正在关闭聊册，安装窗口马上出现……" }}</span>
            <span v-else-if="stagedVersion !== null">
              {{ isRollback ? `已准备好回到 ${stagedVersion}` : `${stagedVersion} 已下好` }}
              · {{ status.staged_channel === "preview" ? "测试渠道 · " : "" }}{{ quick ? "重启聊册后生效" : status.channel == null ? "也可以等下次退出时自动装" : "点击立即更新运行安装程序" }}
            </span>
            <span v-else-if="isDownloading">
              正在下载 {{ downloadingVersion }}，可以继续用
            </span>
            <span
              v-else-if="offeredVersion !== null"
              class="settings-pill is-warn"
            >有新版本 {{ offeredVersion }}</span>
            <span
              v-else-if="knownLatest"
              class="settings-pill is-ok"
              role="status"
              data-testid="update-latest"
            >已是最新版本</span>
            <span v-if="!configured">
              这份聊册没有配置更新来源，无法在应用内更新。
            </span>
            <span v-else-if="status.checked_at === null && offeredVersion === null && stagedVersion === null">尚未检查更新</span>
          </div>
          <div
            v-if="status.runtime_id != null"
            class="settings-row-sub"
            data-testid="runtime-identity"
          >
            {{ status.platform === "macos-arm64" ? "macOS" : "Windows" }} · {{ status.runtime_id.slice(0, 8) }} · {{ status.channel === "preview" ? "接收正式版和测试版" : "仅接收正式版" }}
          </div>
          <p
            v-if="offeredVersion !== null && status.update_kind != null"
            class="settings-row-sub"
          >
            {{ quick ? "快速更新" : status.update_kind === "unavailable" ? "此版本需要完整安装包，尚未提供" : "完整更新" }}{{ offerSize }}。
            {{ quick ? "下载并校验后，点击立即更新重启聊册。" : status.update_kind === "full" ? "需要运行安装程序。" : "" }}
          </p>
          <p
            v-if="metadataUnavailable"
            class="notice-warn"
            role="status"
          >
            {{ status.manifest_state === "stale" ? "更新信息已过期，暂时无法确认是否有新版本。你仍可正常使用聊册。" : "系统时间异常，暂时无法确认更新信息。请校准时间后重试。" }}
          </p>
          <p
            v-if="status.fallback != null"
            class="notice-warn"
            role="status"
          >
            新版本启动失败，已回到 {{ status.current_version }}。
          </p>
          <p
            v-if="snoozed"
            class="settings-row-sub"
          >
            24 小时内不再提醒这个版本。
          </p>
          <div
            v-if="autoCheckText !== null && !restarting"
            class="settings-row-sub"
            data-testid="update-auto-check"
          >
            {{ autoCheckText }}
          </div>
        </div>
        <div
          v-if="!restarting"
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
                  : quick ? `立即更新 ${stagedVersion}` : `重启并安装 ${stagedVersion}`
            }}
          </AppAction>
          <span
            v-else-if="isDownloading"
            class="settings-pill is-run"
          >下载中</span>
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
            更新到 {{ offeredVersion }}
          </AppAction>
          <AppAction
            v-else
            data-feedback-action="检查更新"
            class="button secondary"
            variant="secondary"
            type="button"
            data-testid="check-update"
            :disabled="!configured || controlsBusy"
            @click="checkForUpdates"
          >
            {{ busyAction === "check" ? "正在检查…" : "检查更新" }}
          </AppAction>
          <AppAction
            v-if="!isDownloading && status.channel != null && (offeredVersion !== null || stagedVersion !== null) && !snoozed"
            class="text-action"
            type="button"
            :disabled="controlsBusy"
            @click="postpone"
          >
            以后再说
          </AppAction>
          <AppAction
            v-if="!isDownloading && status.channel != null && (metadataUnavailable || offeredVersion !== null || stagedVersion !== null)"
            class="text-action"
            type="button"
            :disabled="controlsBusy"
            @click="checkForUpdates"
          >
            重新检查
          </AppAction>
        </div>
      </div>

      <div
        v-if="isDownloading && !restarting"
        class="settings-row-extra update-download-extra"
      >
        <UpdateDownloadProgressBar
          :progress="activeDownload"
          :version="downloadingVersion"
          bar-test-id="update-downloading"
        />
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
          </div>
          <p class="settings-row-sub">
            同时接收正式版和测试版，优先更新到更高版本。测试版可能不稳定；关闭后不会降级。
          </p>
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
              <p class="settings-row-sub">
                {{ status.previous_version }} · 本机留着的那一份
              </p>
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
          <div class="settings-row-sub">
            {{ status.previous_version }} · 本机留着的那一份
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
.update-status-row.is-stacked {
  flex-direction: column;
  align-items: stretch;
  gap: 12px;
}
.update-status-row.is-stacked .settings-row-trail {
  justify-content: flex-start;
}
.update-download-extra {
  padding-top: 0;
  border-top: 0;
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
@media (max-width: 47.99rem) {
  .update-status-row {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
  }
  .update-status-row .settings-row-trail {
    justify-content: flex-start;
  }
}
</style>
