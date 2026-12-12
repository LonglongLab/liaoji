<script setup lang="ts">
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { ArchiveApiError, type ServerUpdateApplyRequest, type ServerUpdateStatus } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import ServerManagementFields from "@/components/ServerManagementFields.vue";
import SettingsConfirm from "@/components/SettingsConfirm.vue";
import UpdateDownloadProgressBar from "@/components/UpdateDownloadProgressBar.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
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

const runtimeModeLabel = computed(() => {
  const mode = status.value?.runtime_mode;
  if (mode === "app_layer") return "支持应用层热更新";
  if (mode === "immutable_locked") return "不可变镜像已锁定";
  return "完整镜像模式";
});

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

const hostUpdaterLabel = computed(() => {
  const host = status.value?.host_updater;
  return host !== undefined && host.available ? HOST_UPDATER_LABELS[host.state] : "未启用（可选）";
});

const phaseNotice = computed(() => {
  const current = status.value;
  if (current === null) return null;
  if (current.phase === "snapshotting") return "正在创建升级前数据库快照。";
  if (current.phase === "draining" || current.phase === "restarting") {
    return "正在切换新版本并重启服务，完成后将自动刷新页面。";
  }
  if (current.phase === "host_upgrading") {
    return `宿主机助手正在执行升级：${hostUpdaterLabel.value}。`;
  }
  return null;
});

const offerSizeLabel = computed(() => {
  const size = status.value?.offer_size ?? null;
  return size !== null && size > 0 ? formatBytes(size) : null;
});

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
  busy.value = true;
  actionError.value = null;
  try {
    await api.updateRemoteUpdatePreferences({ auto_check_enabled: target.checked });
    await statusQuery.refetch();
  } catch (error: unknown) {
    actionError.value = errorMessage(error, "保存更新偏好失败。");
  } finally {
    busy.value = false;
  }
};

const selectChannel = async (channel: "stable" | "preview"): Promise<void> => {
  if (busy.value || status.value === null || status.value.channel === channel) return;
  busy.value = true;
  actionError.value = null;
  actionMessage.value = null;
  try {
    const updated = await api.updateRemoteUpdatePreferences({ channel });
    queryClient.setQueryData(STATUS_QUERY_KEY, updated);
  } catch (error: unknown) {
    actionError.value = errorMessage(error, "切换更新渠道失败。");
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
        当前渠道暂未发布更新清单，可切换其他渠道或稍后再试。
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
          :progress="status.download_progress"
          :version="status.available_version"
        />
      </div>

      <div class="settings-list">
        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">当前服务版本</div>
            <div class="settings-row-sub">底座版本 v{{ status.builtin_version }} · {{ runtimeModeLabel }}</div>
          </div>
          <div class="settings-row-trail">
            <span class="status-badge is-neutral" data-testid="server-current-version">v{{ status.current_version }}</span>
          </div>
        </div>

        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">更新检查</div>
            <div class="settings-row-sub">
              {{ status.checked_at ? `上次检查 ${formatDateTimeSeparator(status.checked_at)}` : "尚未检查过更新" }}
            </div>
          </div>
          <div class="settings-row-trail">
            <AppAction
              variant="secondary"
              type="button"
              :disabled="busy || isApplying"
              data-testid="server-update-check-button"
              @click="checkNow"
            >
              {{ status.phase === "checking" || busy ? "检查中…" : "立即检查更新" }}
            </AppAction>
          </div>
        </div>

        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">每日自动检查更新</div>
            <div class="settings-row-sub">仅检查并提醒，绝不静默安装。</div>
          </div>
          <div class="settings-row-trail">
            <input
              class="settings-switch"
              type="checkbox"
              aria-label="每日自动检查更新"
              :checked="status.auto_check_enabled"
              :disabled="busy"
              data-testid="server-update-auto-check"
              @change="toggleAutoCheck"
            >
          </div>
        </div>

        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">更新渠道</div>
            <div class="settings-row-sub">预览版含最新改进，正式版更稳定。</div>
          </div>
          <div class="settings-row-trail">
            <div class="server-update-channels" role="group" aria-label="更新渠道">
              <button
                type="button"
                class="server-channel-btn"
                :class="{ 'is-active': status.channel === 'stable' }"
                :disabled="busy || isApplying"
                data-testid="server-channel-stable"
                @click="selectChannel('stable')"
              >正式版</button>
              <button
                type="button"
                class="server-channel-btn"
                :class="{ 'is-active': status.channel === 'preview' }"
                :disabled="busy || isApplying"
                data-testid="server-channel-preview"
                @click="selectChannel('preview')"
              >预览版</button>
            </div>
          </div>
        </div>
      </div>

      <AppNotice v-if="hasUpdate && status.update_kind === 'quick'" tone="info" layout="callout" :title="`发现新版本 v${status.available_version}`" data-testid="server-update-offer-quick">
        <p v-if="status.release_notes_summary">{{ status.release_notes_summary }}</p>
        <p>支持应用层快速热更新{{ offerSizeLabel ? `（约 ${offerSizeLabel}）` : "" }}。更新前会自动备份数据库。</p>
        <template #actions>
          <AppAction variant="primary" type="button" :disabled="busy || isApplying" data-testid="server-update-apply-quick" @click="openApplyDialog('quick')">
            应用热更新并重启
          </AppAction>
        </template>
      </AppNotice>

      <AppNotice v-else-if="hasUpdate && status.update_kind === 'full_host'" tone="info" layout="callout" :title="`发现完整镜像更新 v${status.available_version}`" data-testid="server-update-offer-full-host">
        <p v-if="status.release_notes_summary">{{ status.release_notes_summary }}</p>
        <p>此版本更新了基础运行环境。将由宿主机受限助手拉取签名镜像。</p>
        <template #actions>
          <AppAction variant="primary" type="button" :disabled="busy || isApplying" data-testid="server-update-apply-host" @click="openApplyDialog('host_full')">
            通过宿主机助手升级
          </AppAction>
        </template>
      </AppNotice>

      <AppNotice v-else-if="hasUpdate && status.update_kind === 'full_cli'" tone="amber" layout="callout" :title="`发现完整镜像更新 v${status.available_version}`" data-testid="server-update-offer-full-cli">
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
        <div class="settings-row">
          <div class="settings-row-main">
            <div class="settings-row-title">宿主机镜像更新助手</div>
            <div class="settings-row-sub">仅在基础镜像变更时需要，不挂载 Docker 套接字。</div>
          </div>
          <div class="settings-row-trail">
            <span
              class="status-badge"
              :class="status.host_updater.available ? 'is-safe' : 'is-neutral'"
              data-testid="server-host-updater-badge"
            >{{ hostUpdaterLabel }}</span>
          </div>
        </div>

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

.server-update-channels {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-btn);
  background: var(--surface-sunken);
}

.server-channel-btn {
  padding: 5px 12px;
  border: 0;
  border-radius: calc(var(--radius-btn) - 2px);
  background: transparent;
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.server-channel-btn.is-active {
  background: var(--surface);
  color: var(--ink-strong);
  font-weight: 600;
}

.server-channel-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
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
</style>
