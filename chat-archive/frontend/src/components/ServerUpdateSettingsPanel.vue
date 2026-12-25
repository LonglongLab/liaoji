<script setup lang="ts">
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { ArchiveApiError, type ServerUpdateApplyRequest, type ServerUpdateStatus } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import ServerHostUpdaterRow from "@/components/ServerHostUpdaterRow.vue";
import ServerManagementFields from "@/components/ServerManagementFields.vue";
import SettingsConfirm from "@/components/SettingsConfirm.vue";
import SettingsTip from "@/components/SettingsTip.vue";
import UpdateDownloadProgressBar from "@/components/UpdateDownloadProgressBar.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import {
  describeServerAutoCheckFailure,
  describeServerAutoCheckSchedule,
  describeServerUpdatePhase,
  formatServerHostUpdaterLabel,
  formatServerRuntimeModeLabel,
} from "@/lib/remoteUpdateReminder";
import {
  announceServerVersionReload,
  consumePostReloadVersion,
  handoffPendingServerReload,
  markServerVersionReloaded,
  rememberPostReloadVersion,
} from "@/lib/serverReloadSync";
import { errorMessage } from "@/utils/errors";
import { formatBytes } from "@/utils/format";
import { formatDateTimeSeparator } from "@/utils/time";

const props = defineProps<{
  reloadPage?: () => void;
  reloadDelayMs?: number;
}>();

const api = useArchiveApi();
const queryClient = useQueryClient();
const STATUS_QUERY_KEY = ["remote-server-updates-status"] as const;
const ACTIVE_PHASES = new Set<ServerUpdateStatus["phase"]>(["checking", "downloading", "snapshotting", "draining", "restarting", "host_upgrading"]);
const awaitingVersion = ref<string | null>(null);

const statusQuery = useQuery({
  queryKey: STATUS_QUERY_KEY,
  queryFn: (): Promise<ServerUpdateStatus> => api.getRemoteUpdateStatus(),
  retry: false,
  refetchInterval: (query) => {
    if (awaitingVersion.value !== null) return 1000;
    const data = query.state.data;
    return data !== undefined && ACTIVE_PHASES.has(data.phase) ? 1500 : false;
  },
});

const status = computed(() => statusQuery.data.value ?? null);
const loading = computed(() => statusQuery.isLoading.value && status.value === null);
const loadError = computed(() => {
  if (status.value !== null || statusQuery.error.value === null) return null;
  return errorMessage(statusQuery.error.value, "暂时无法读取服务端更新状态。");
});

const postReloadVersion = consumePostReloadVersion();
const busy = ref(false);
const actionError = ref<string | null>(null);
const actionMessage = ref<string | null>(
  postReloadVersion !== null ? `服务端已切换到版本 ${postReloadVersion}。` : null,
);
const reloadingVersion = ref<string | null>(null);
let reloadTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
const copiedCommand = ref(false);

type PendingDialog =
  | { kind: "apply"; mode: ServerUpdateApplyRequest["mode"]; version: string }
  | { kind: "rollback"; version: string };

const pendingDialog = ref<PendingDialog | null>(null);
const proofRef = ref<ServerManagementHandle | null>(null);

const runtimeModeLabel = computed(() => formatServerRuntimeModeLabel(status.value?.runtime_mode));
const hostUpdaterLabel = computed(() => formatServerHostUpdaterLabel(status.value?.host_updater));
const phaseNotice = computed(() => describeServerUpdatePhase(status.value, hostUpdaterLabel.value));

const offerSizeLabel = computed(() => {
  const size = status.value?.offer_size ?? null;
  return size !== null && size > 0 ? formatBytes(size) : null;
});

const offerChannelBadge = computed(() => {
  const ch = status.value?.offer_channel;
  return ch === "preview" ? "预览版" : ch === "stable" ? "正式版" : null;
});
const autoCheckFailureText = computed(() => describeServerAutoCheckFailure(status.value));
const autoCheckScheduleText = computed(() => describeServerAutoCheckSchedule(status.value));

const hasUpdate = computed(() => status.value?.available_version !== null && status.value?.available_version !== undefined);
const isApplying = computed(() => status.value !== null && ACTIVE_PHASES.has(status.value.phase) && status.value.phase !== "checking");
const channelUnpublished = computed(
  () =>
    status.value !== null &&
    !hasUpdate.value &&
    status.value.manifest_state === "channel_unpublished" &&
    actionError.value === null &&
    actionMessage.value === null &&
    phaseNotice.value === null,
);
const channelUnpublishedText = computed(() =>
  status.value?.channel === "preview"
    ? "当前暂未发布可用的更新清单，请稍后再试。"
    : "当前暂未发布正式版清单，可开启「接收预览版」或稍后再试。",
);

const triggerReload = (): void => {
  if (reloadTimer !== null) {
    globalThis.clearTimeout(reloadTimer);
    reloadTimer = null;
  }
  if (reloadingVersion.value !== null) {
    markServerVersionReloaded(reloadingVersion.value);
  }
  if (props.reloadPage) props.reloadPage();
  else globalThis.window.location.reload();
};

watch(
  () => [status.value?.current_version, status.value?.phase, status.value?.last_error_code] as const,
  ([next, phase, errCode], [prev]) => {
    if (prev !== undefined && next !== undefined && next !== prev) {
      awaitingVersion.value = null;
      actionError.value = null;
      if (reloadingVersion.value !== next) {
        reloadingVersion.value = next;
        actionMessage.value = `服务端已切换到版本 ${next}，正在刷新页面…`;
        rememberPostReloadVersion(next);
        announceServerVersionReload(next);
        reloadTimer = globalThis.setTimeout(triggerReload, props.reloadDelayMs ?? 800);
      }
    } else if (awaitingVersion.value !== null && phase === "idle" && errCode !== null) {
      awaitingVersion.value = null;
    }
  },
);

onBeforeUnmount(() => {
  const pendingReload = reloadTimer !== null;
  if (reloadTimer !== null) {
    globalThis.clearTimeout(reloadTimer);
    reloadTimer = null;
  }
  if (pendingReload && reloadingVersion.value !== null) {
    triggerReload();
    return;
  }
  if (
    (awaitingVersion.value !== null || isApplying.value) &&
    reloadingVersion.value === null &&
    status.value !== null
  ) {
    handoffPendingServerReload(status.value.current_version);
  }
});

const refreshStatus = async (): Promise<void> => {
  await statusQuery.refetch();
};

const checkNow = async (): Promise<void> => {
  if (busy.value) return;
  busy.value = true;
  actionError.value = null;
  actionMessage.value = null;
  try {
    const updated = await api.checkRemoteUpdates();
    queryClient.setQueryData(STATUS_QUERY_KEY, updated);
    if (updated.available_version !== null) {
      actionMessage.value = `发现新版本 ${updated.available_version}。`;
    } else if (updated.manifest_state !== "channel_unpublished") {
      actionMessage.value = "当前已是最新版本。";
    }
  } catch (error: unknown) {
    actionError.value = errorMessage(error, "检查更新失败，请稍后重试。");
    try {
      const refreshed = await api.getRemoteUpdateStatus();
      queryClient.setQueryData(STATUS_QUERY_KEY, refreshed);
    } catch {
      // Keep the original check error if refreshing status also fails.
    }
  } finally {
    busy.value = false;
  }
};

const toggleAutoCheck = async (event: Event): Promise<void> => {
  const target = event.target as HTMLInputElement;
  if (busy.value || status.value === null) return;
  const previous = status.value.auto_check_enabled;
  const nextEnabled = target.checked;
  busy.value = true;
  actionError.value = null;
  actionMessage.value = null;
  let savedPreference = false;
  try {
    const saved = await api.updateRemoteUpdatePreferences({ auto_check_enabled: nextEnabled });
    savedPreference = true;
    queryClient.setQueryData(STATUS_QUERY_KEY, saved);
    if (!previous && nextEnabled && saved.configured) {
      const checked = await api.checkRemoteUpdates();
      queryClient.setQueryData(STATUS_QUERY_KEY, checked);
    } else {
      await statusQuery.refetch();
    }
  } catch (error: unknown) {
    if (!savedPreference) {
      target.checked = previous;
      actionError.value = errorMessage(error, "保存更新偏好失败。");
    } else {
      actionError.value = "设置已保存，暂时无法检查新版本。请稍后重试。";
      try {
        const refreshed = await api.getRemoteUpdateStatus();
        queryClient.setQueryData(STATUS_QUERY_KEY, refreshed);
      } catch {
        // Keep the saved preference error if refreshing status also fails.
      }
    }
  } finally {
    busy.value = false;
  }
};

const togglePreview = async (event: Event): Promise<void> => {
  const target = event.target as HTMLInputElement;
  if (busy.value || status.value === null) return;
  const nextChannel: "stable" | "preview" = target.checked ? "preview" : "stable";
  if (status.value.channel === nextChannel) return;
  const previousChecked = status.value.channel === "preview";
  busy.value = true;
  actionError.value = null;
  actionMessage.value = null;
  let savedChannel = false;
  try {
    const saved = await api.updateRemoteUpdatePreferences({ channel: nextChannel });
    savedChannel = true;
    queryClient.setQueryData(STATUS_QUERY_KEY, saved);
    const checked = await api.checkRemoteUpdates();
    queryClient.setQueryData(STATUS_QUERY_KEY, checked);
  } catch (error: unknown) {
    if (!savedChannel) {
      target.checked = previousChecked;
      actionError.value = errorMessage(error, "切换更新偏好失败。");
    } else {
      actionError.value = "渠道已保存，暂时无法检查新版本。请稍后重试。";
      try {
        const refreshed = await api.getRemoteUpdateStatus();
        queryClient.setQueryData(STATUS_QUERY_KEY, refreshed);
      } catch {
        // Keep the saved channel error if refreshing status also fails.
      }
    }
  } finally {
    busy.value = false;
  }
};

const copyUpgradeCommand = async (): Promise<void> => {
  const command = status.value?.upgrade_command;
  if (!command) return;
  try {
    await globalThis.navigator.clipboard.writeText(command);
    copiedCommand.value = true;
    globalThis.setTimeout(() => {
      copiedCommand.value = false;
    }, 2200);
  } catch {
    actionError.value = "未能复制到剪贴板，请手动选中复制。";
  }
};

const openApplyDialog = (mode: ServerUpdateApplyRequest["mode"]): void => {
  const version = status.value?.available_version;
  if (!version) return;
  actionError.value = null;
  actionMessage.value = null;
  pendingDialog.value = { kind: "apply", mode, version };
};

const openRollbackDialog = (): void => {
  const version = status.value?.previous_version;
  if (!version) return;
  actionError.value = null;
  actionMessage.value = null;
  pendingDialog.value = { kind: "rollback", version };
};

const closeDialog = (): void => {
  if (busy.value) return;
  proofRef.value?.clear();
  pendingDialog.value = null;
};

const confirmPendingAction = async (): Promise<void> => {
  const dialog = pendingDialog.value;
  if (dialog === null || busy.value) return;
  busy.value = true;
  actionError.value = null;
  try {
    const authorized = proofRef.value ? await proofRef.value.authorize() : true;
    if (!authorized) return;
    const nextStatus =
      dialog.kind === "apply"
        ? await api.applyRemoteUpdate({ version: dialog.version, confirm: true, mode: dialog.mode })
        : await api.rollbackRemoteUpdate({ confirm: true });
    awaitingVersion.value = dialog.version;
    queryClient.setQueryData(STATUS_QUERY_KEY, nextStatus);
    actionMessage.value =
      dialog.kind === "rollback"
        ? `正在回退到版本 ${dialog.version}。`
        : dialog.mode === "host_full"
          ? "已通知宿主机助手开始镜像升级。"
          : "已开始下载并校验更新包。";
    proofRef.value?.clear();
    pendingDialog.value = null;
    void statusQuery.refetch();
  } catch (error: unknown) {
    if (proofRef.value?.requireProof(error)) return;
    if (error instanceof ArchiveApiError) actionError.value = error.message;
    else actionError.value = "操作未能启动，请稍后重试。";
  } finally {
    busy.value = false;
  }
};
</script>

<template>
  <section class="server-updates-panel" data-testid="server-update-settings-panel">
    <p v-if="loading" class="remote-settings-caption" role="status">正在读取服务更新状态…</p>

    <AppNotice v-else-if="loadError !== null" tone="danger" layout="bar">
      {{ loadError }}
      <template #actions>
        <AppAction variant="secondary" type="button" @click="refreshStatus">重试</AppAction>
      </template>
    </AppNotice>

    <template v-else-if="status !== null">
      <AppNotice v-if="actionError !== null" tone="danger" layout="inline" data-testid="server-update-error">
        {{ actionError }}
      </AppNotice>
      <AppNotice v-if="actionMessage !== null" tone="safe" :layout="reloadingVersion !== null ? 'bar' : 'inline'" data-testid="server-update-message">
        {{ actionMessage }}
        <template v-if="reloadingVersion !== null" #actions>
          <AppAction variant="secondary" type="button" data-testid="server-update-reload-now" @click="triggerReload">立即刷新</AppAction>
        </template>
      </AppNotice>
      <AppNotice v-if="channelUnpublished" tone="info" layout="inline" data-testid="server-update-channel-unpublished">
        {{ channelUnpublishedText }}
      </AppNotice>
      <AppNotice v-if="phaseNotice !== null" tone="info" layout="callout" title="更新进行中" data-testid="server-update-phase">
        {{ phaseNotice }}
      </AppNotice>

      <div
        v-if="status.phase === 'downloading' && status.download_progress !== null"
        class="server-update-progress"
        data-testid="server-update-download-progress"
      >
        <UpdateDownloadProgressBar
          inline
          :progress="status.download_progress"
          :version="status.available_version"
        />
      </div>

      <div class="settings-list">
        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title server-version-title">
              <span>聊册服务</span>
              <span class="status-badge is-neutral" data-testid="server-current-version">v{{ status.current_version }}</span>
              <template v-if="hasUpdate">
                <span class="server-version-arrow" aria-hidden="true">→</span>
                <span class="status-badge is-safe">v{{ status.available_version }}</span>
              </template>
              <SettingsTip
                symbol="i"
                label="服务环境与检查信息"
              >
                <span class="settings-tip-line">底座版本 v{{ status.builtin_version }} · {{ runtimeModeLabel }}</span>
                <span class="settings-tip-line">{{ status.checked_at ? `上次检查 ${formatDateTimeSeparator(status.checked_at)}` : "尚未检查过更新" }}</span>
                <template v-if="autoCheckScheduleText !== null">
                  <span class="settings-tip-line" data-testid="server-auto-check-schedule">{{ autoCheckScheduleText }}</span>
                  <span class="settings-tip-line">开启后每 30 分钟左右检查一次，打开或切回网页时也会按需补查。</span>
                </template>
              </SettingsTip>
            </div>
            <div
              v-if="autoCheckFailureText !== null"
              class="settings-row-sub"
              data-testid="server-auto-check-failure"
            >
              {{ autoCheckFailureText }}
            </div>
          </div>
          <div class="settings-row-trail">
            <AppAction
              variant="secondary"
              type="button"
              :aria-busy="status.phase === 'checking' || busy"
              :disabled="busy || isApplying || status.phase === 'checking'"
              data-testid="server-update-check-button"
              @click="checkNow"
            >
              {{ status.phase === "checking" || busy ? "检查中…" : "检查更新" }}
            </AppAction>
          </div>
        </div>

        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">
              <label for="server-update-auto-check">有新版本时提醒我</label>
              <SettingsTip label="提醒说明">
                开启后服务端每 30 分钟左右自动检查，打开网页时也会按需补查。
                关闭后只在手动点「检查更新」时联网检查，绝不静默安装。
              </SettingsTip>
            </div>
          </div>
          <div class="settings-row-trail">
            <input
              id="server-update-auto-check"
              class="settings-switch"
              type="checkbox"
              aria-label="有新版本时提醒我"
              :checked="status.auto_check_enabled"
              :disabled="busy"
              data-testid="server-update-auto-check"
              @change="toggleAutoCheck"
            >
          </div>
        </div>

        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">
              <label for="server-update-preview">接收预览版</label>
              <SettingsTip label="预览版说明">
                同时接收正式版和预览版，优先更新到更高版本。预览版可能不稳定；关闭后不会降级。
              </SettingsTip>
            </div>
          </div>
          <div class="settings-row-trail">
            <input
              id="server-update-preview"
              class="settings-switch"
              type="checkbox"
              aria-label="接收预览版"
              :checked="status.channel === 'preview'"
              :disabled="busy || isApplying"
              data-testid="server-channel-preview-switch"
              @change="togglePreview"
            >
          </div>
        </div>
      </div>

      <AppNotice
        v-if="hasUpdate && status.update_kind === 'quick'"
        tone="info"
        layout="callout"
        :title="`发现新版本 v${status.available_version}${offerChannelBadge ? `（${offerChannelBadge}）` : ''}`"
        data-testid="server-update-offer-quick"
      >
        <p v-if="status.release_notes_summary">{{ status.release_notes_summary }}</p>
        <p>支持应用层快速热更新{{ offerSizeLabel ? `（约 ${offerSizeLabel}）` : "" }}。更新前会自动备份数据库。</p>
        <template #actions>
          <AppAction variant="primary" type="button" :disabled="busy || isApplying" data-testid="server-update-apply-quick" @click="openApplyDialog('quick')">
            应用热更新并重启
          </AppAction>
        </template>
      </AppNotice>

      <AppNotice
        v-else-if="hasUpdate && status.update_kind === 'full_host'"
        tone="info"
        layout="callout"
        :title="`发现完整镜像更新 v${status.available_version}${offerChannelBadge ? `（${offerChannelBadge}）` : ''}`"
        data-testid="server-update-offer-full-host"
      >
        <p v-if="status.release_notes_summary">{{ status.release_notes_summary }}</p>
        <p>此版本更新了基础运行环境。将由宿主机受限助手拉取签名镜像。</p>
        <template #actions>
          <AppAction variant="primary" type="button" :disabled="busy || isApplying" data-testid="server-update-apply-host" @click="openApplyDialog('host_full')">
            通过宿主机助手升级
          </AppAction>
        </template>
      </AppNotice>

      <AppNotice
        v-else-if="hasUpdate && status.update_kind === 'full_cli'"
        tone="amber"
        layout="callout"
        :title="`发现完整镜像更新 v${status.available_version}${offerChannelBadge ? `（${offerChannelBadge}）` : ''}`"
        data-testid="server-update-offer-full-cli"
      >
        <p>此版本更新了基础运行环境。请在服务器终端运行下方升级命令。</p>
        <code class="server-update-command">{{ status.upgrade_command }}</code>
        <template #actions>
          <AppAction variant="secondary" type="button" data-testid="server-update-copy-command" @click="copyUpgradeCommand">
            {{ copiedCommand ? "已复制命令" : "复制升级命令" }}
          </AppAction>
        </template>
      </AppNotice>

      <AppNotice v-else-if="status.immutable_locked" tone="neutral" layout="callout" title="已锁定为不可变镜像模式" data-testid="server-update-immutable-notice">
        <p>当前环境已关闭容器内热更新。如需升级，请在服务器终端执行命令。</p>
        <code class="server-update-command">{{ status.upgrade_command }}</code>
        <template #actions>
          <AppAction variant="secondary" type="button" @click="copyUpgradeCommand">
            {{ copiedCommand ? "已复制命令" : "复制升级命令" }}
          </AppAction>
        </template>
      </AppNotice>

      <div class="settings-list server-update-meta">
        <ServerHostUpdaterRow
          :host-updater="status.host_updater"
          :label="hostUpdaterLabel"
          :upgrade-command="status.upgrade_command"
          @copied="actionError = null"
          @copy-error="(message) => { actionError = message; }"
        />

        <div v-if="status.pre_upgrade_snapshot_at !== null" class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">最近升级前快照</div>
            <div class="settings-row-sub">自动保留最近 3 份核心数据库快照。</div>
          </div>
          <div class="settings-row-trail">
            <span class="status-badge is-neutral">{{ formatDateTimeSeparator(status.pre_upgrade_snapshot_at) }}</span>
          </div>
        </div>

        <div v-if="status.previous_version !== null" class="settings-row" data-testid="server-rollback-row">
          <div class="settings-row-main">
            <div class="settings-row-title">版本回退</div>
            <div v-if="status.rollback_blocked_reason === 'schema_migrated'" class="settings-row-sub">
              数据库结构已升级。无法直接回退到 v{{ status.previous_version }}。
            </div>
            <div v-else class="settings-row-sub">
              可回退到上一个已验证版本 v{{ status.previous_version }}。
            </div>
          </div>
          <div class="settings-row-trail">
            <AppAction
              variant="secondary"
              type="button"
              :disabled="busy || isApplying || status.rollback_blocked_reason !== null"
              data-testid="server-update-rollback-button"
              @click="openRollbackDialog"
            >回退版本</AppAction>
          </div>
        </div>
      </div>
    </template>

    <SettingsConfirm
      v-if="pendingDialog !== null"
      :title="pendingDialog.kind === 'apply' ? `确认升级到 v${pendingDialog.version}` : `确认回退到 v${pendingDialog.version}`"
      :busy="busy"
      dismissible
      @close="closeDialog"
    >
      <p v-if="pendingDialog.kind === 'apply' && pendingDialog.mode === 'quick'">升级前会自动备份核心数据库。服务将短暂重启几秒。</p>
      <p v-else-if="pendingDialog.kind === 'apply'">将通知宿主机拉取官方签名镜像。容器重建期间服务会短暂中断。</p>
      <p v-else>将切换回上一个已验证的应用层版本。服务会短暂重启几秒。</p>
      <ServerManagementFields
        ref="proofRef"
        :disabled="busy"
        autofocus
        heading="管理员身份确认"
        description="执行服务端升级或回退前需要验证身份。"
        @submit="confirmPendingAction"
      />
      <template #actions>
        <AppAction variant="secondary" type="button" :disabled="busy" @click="closeDialog">取消</AppAction>
        <AppAction variant="primary" type="button" :disabled="busy" data-testid="server-update-confirm-submit" @click="confirmPendingAction">
          {{ busy ? "正在处理…" : "确认执行" }}
        </AppAction>
      </template>
    </SettingsConfirm>
  </section>
</template>

<style scoped>
.server-updates-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.server-version-title {
  flex-wrap: wrap;
}

.server-version-arrow {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.server-update-command {
  display: block;
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-btn);
  background: var(--surface-sunken);
  color: var(--ink-strong);
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace);
  font-size: 12px;
  font-variant-ligatures: none;
  font-feature-settings: "liga" 0, "calt" 0;
  overflow-wrap: anywhere;
}

.server-update-progress {
  padding: 12px 14px;
  border: 1px solid var(--rule);
  border-radius: 10px;
  background: var(--surface);
}

.server-update-progress :deep(.update-dl.is-inline) {
  padding-top: 0;
}
</style>
