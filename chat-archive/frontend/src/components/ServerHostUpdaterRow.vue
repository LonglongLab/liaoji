<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";

import type { ServerUpdateStatus } from "@/api/archiveApi";
import SettingsTip from "@/components/SettingsTip.vue";
import AppAction from "@/components/ui/AppAction.vue";
import {
  deriveHostUpdaterEnableCommand,
  describeServerHostUpdaterFailure,
  serverHostUpdaterBadgeTone,
} from "@/lib/remoteUpdateReminder";
import { copyText } from "@/utils/clipboard";

const props = defineProps<{
  hostUpdater: ServerUpdateStatus["host_updater"];
  label: string;
  upgradeCommand: string;
}>();

const emit = defineEmits<{
  copied: [];
  copyError: [message: string];
}>();

const copied = ref(false);
let resetTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
let unmounted = false;

const enableCommand = computed(() => deriveHostUpdaterEnableCommand(props.upgradeCommand));
const badgeTone = computed(() => serverHostUpdaterBadgeTone(props.hostUpdater));
const failureText = computed(() => describeServerHostUpdaterFailure(props.hostUpdater));

onBeforeUnmount(() => {
  unmounted = true;
  if (resetTimer !== null) {
    globalThis.clearTimeout(resetTimer);
    resetTimer = null;
  }
});

const copyEnableCommand = async (): Promise<void> => {
  if (resetTimer !== null) {
    globalThis.clearTimeout(resetTimer);
    resetTimer = null;
  }
  const ok = await copyText(enableCommand.value);
  if (unmounted) return;
  if (ok) {
    copied.value = true;
    emit("copied");
    resetTimer = globalThis.setTimeout(() => {
      if (unmounted) return;
      copied.value = false;
      resetTimer = null;
    }, 2200);
    return;
  }
  copied.value = false;
  emit("copyError", "未能复制到剪贴板，请手动选中复制。");
};
</script>

<template>
  <div class="settings-row">
    <div class="settings-row-main">
      <div class="settings-row-title">
        <span>宿主机镜像更新助手</span>
        <SettingsTip label="宿主机助手说明">
          <span class="settings-tip-line">仅在基础镜像变更时需要，不挂载 Docker 套接字。</span>
          <span
            v-if="!hostUpdater.available"
            class="settings-tip-line"
          >适用于带 systemd 的 Linux 服务器；旧部署请先执行一次升级命令再启用。</span>
        </SettingsTip>
      </div>
      <div
        v-if="failureText !== null"
        class="settings-row-sub server-host-updater-error"
        role="alert"
        data-testid="server-host-updater-error"
      >
        <span>{{ failureText }}</span>
        <code v-if="hostUpdater.last_error_code !== null" class="server-host-updater-code">{{ hostUpdater.last_error_code }}</code>
      </div>
    </div>
    <div class="settings-row-trail">
      <span
        class="status-badge"
        :class="badgeTone"
        data-testid="server-host-updater-badge"
      >{{ label }}</span>
    </div>
  </div>
  <div
    v-if="!hostUpdater.available"
    class="settings-row-extra server-host-updater-guide"
    data-testid="server-host-updater-guide"
  >
    <p class="server-host-updater-hint">在服务器终端运行以下命令即可启用网页端镜像升级：</p>
    <div class="server-host-updater-cmd-row">
      <code class="server-host-updater-command" data-testid="server-host-updater-command">{{ enableCommand }}</code>
      <AppAction
        variant="secondary"
        type="button"
        data-testid="server-host-updater-copy-command"
        @click="copyEnableCommand"
      >
        {{ copied ? "已复制命令" : "复制开启命令" }}
      </AppAction>
    </div>
  </div>
</template>

<style scoped>
.server-host-updater-guide {
  padding-top: 10px;
}

.server-host-updater-hint {
  margin: 0;
  color: var(--ink-faint);
  font-size: 12.5px;
  line-height: 1.5;
}

.server-host-updater-cmd-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.server-host-updater-command {
  display: block;
  flex: 1 1 240px;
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

.server-host-updater-error {
  color: var(--danger);
}

.server-host-updater-code {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--danger-bg);
  color: var(--danger);
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace);
  font-size: 11.5px;
}
</style>
