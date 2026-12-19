<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { useQuery } from "@tanstack/vue-query";
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { ArchiveApiError, type BrowserSessionSummary, type RemoteDeviceSummary, type ServerUpdateStatus } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import { workspaceKey } from "@/lib/workspaceContext";
import AppShell from "@/components/AppShell.vue";
import AboutSection from "@/components/AboutSection.vue";
import AgentAccessSection from "@/components/AgentAccessSection.vue";
import AppearanceSettingsPanel from "@/components/AppearanceSettingsPanel.vue";
import BackupSettingsPanel from "@/components/BackupSettingsPanel.vue";
import QrCode from "@/components/QrCode.vue";
import RemoteDiagnosticsSection from "@/components/RemoteDiagnosticsSection.vue";
import RemoteReauthSection from "@/components/RemoteReauthSection.vue";
import DeviceInfoIcon from "@/components/DeviceInfoIcon.vue";
import SettingsConfirm from "@/components/SettingsConfirm.vue";
import ObjectStorageSettingsPanel from "@/components/ObjectStorageSettingsPanel.vue";
import RemoteSettingsSummary from "@/components/RemoteSettingsSummary.vue";
import SemanticSettingsPanel from "@/components/SemanticSettingsPanel.vue";
import ServerPairingCard from "@/components/ServerPairingCard.vue";
import ServerUpdateSettingsPanel from "@/components/ServerUpdateSettingsPanel.vue";
import { capabilityState } from "@/lib/capabilities";
import { recordBrowserClientInfo } from "@/lib/browserClientInfo";
import { remoteReminderVersion } from "@/lib/remoteUpdateReminder";
import { errorMessage } from "@/utils/errors";
import { formatDateTimeSeparator } from "@/utils/time";
import { useCapabilityStore } from "@/stores/capabilities";
import { useReauthStore } from "@/stores/reauth";
import { useRemoteAuthStore } from "@/stores/remoteAuth";

// 这一页今天不画附件，但每一条远程路由都要说得出自己是哪一端：漏一个是
// 静默的，而共用组件里那几个按工作区分叉的词随时会走到这里来。
provide(workspaceKey, "remote");

const api = useArchiveApi();
const auth = useRemoteAuthStore();
const reauth = useReauthStore();
const capabilities = useCapabilityStore();
const router = useRouter();
const route = useRoute();

const media = globalThis.matchMedia("(max-width: 47.99rem)");
const mobile = ref(media.matches);
const onMediaChange = (event: MediaQueryListEvent): void => { mobile.value = event.matches; };
media.addEventListener("change", onMediaChange);
onBeforeUnmount(() => media.removeEventListener("change", onMediaChange));
const stateOf = (id: "totp" | "browser-session" | "device-revocation" | "remote-backup" | "object-storage-config" | "backup-management" | "pairing-code" | "agent-access" | "semantic-management" | "server-updates") =>
  capabilityState(capabilities.deployment, capabilities.states, id);

type GroupId = "security" | "appearance" | "ai" | "sync-backup" | "about";
interface GroupDefinition {
  id: GroupId;
  label: string;
}

const hasAgentAccess = computed(() => stateOf("agent-access") !== "unsupported");
const hasSemanticManagement = computed(() => stateOf("semantic-management") !== "unsupported");
const hasSyncDevices = computed(() => stateOf("device-revocation") !== "unsupported");
const hasObjectStorage = computed(() => stateOf("object-storage-config") !== "unsupported");
const hasRemoteBackup = computed(() => stateOf("remote-backup") !== "unsupported");
const hasStorageOrBackup = computed(() => hasObjectStorage.value || hasRemoteBackup.value);
const hasServerUpdates = computed(() => stateOf("server-updates") !== "unsupported");

const serverUpdateStatusQuery = useQuery({
  queryKey: ["remote-server-updates-status"] as const,
  queryFn: (): Promise<ServerUpdateStatus> => api.getRemoteUpdateStatus(),
  enabled: computed(() => hasServerUpdates.value && typeof api.getRemoteUpdateStatus === "function"),
  retry: false,
  staleTime: 30_000,
});
const serverUpdateBadgeVersion = computed(() =>
  hasServerUpdates.value ? remoteReminderVersion(serverUpdateStatusQuery.data.value) : null,
);

const groups = computed<GroupDefinition[]>(() => [
  { id: "security", label: "登录与安全" },
  { id: "appearance", label: "外观" },
  { id: "ai", label: "AI 与检索" },
  { id: "sync-backup", label: "同步与备份" },
  { id: "about", label: hasServerUpdates.value ? "更新与关于" : "关于" },
]);

const isGroupVisible = (id: GroupId): boolean => {
  switch (id) {
    case "security":
      return stateOf("browser-session") !== "unsupported";
    case "appearance":
    case "about":
      return true;
    case "ai":
      return hasAgentAccess.value || hasSemanticManagement.value;
    case "sync-backup":
      return hasSyncDevices.value || hasStorageOrBackup.value;
  }
};

const visibleGroups = computed(() => groups.value.filter(group => isGroupVisible(group.id)));

// 兼容所有历史 #hash 深链：外部跳转（配对、MCP 审批、更新提醒、存储/备份二级页）均落到对应分组并定位。
const itemGroups: Readonly<Record<string, GroupId>> = {
  security: "security",
  appearance: "appearance",
  ai: "ai",
  "agent-access": "ai",
  semantic: "ai",
  "sync-backup": "sync-backup",
  devices: "sync-backup",
  remote: "sync-backup",
  storage: "sync-backup",
  backup: "sync-backup",
  updates: "about",
  diagnostics: "about",
  about: "about",
};

const isHashUnsupported = (rawHash: string): boolean => {
  switch (rawHash) {
    case "security":
      return !isGroupVisible("security");
    case "ai":
      return !isGroupVisible("ai");
    case "agent-access":
      return !hasAgentAccess.value;
    case "semantic":
      return !hasSemanticManagement.value;
    case "sync-backup":
      return !isGroupVisible("sync-backup");
    case "devices":
      return !hasSyncDevices.value;
    case "remote":
      return !hasStorageOrBackup.value;
    case "storage":
      return !hasObjectStorage.value;
    case "backup":
      return !hasRemoteBackup.value;
    case "updates":
      return !hasServerUpdates.value;
    default:
      return false;
  }
};

const subpage = computed(() => route.hash === "#storage" ? "storage" : route.hash === "#backup" ? "backup" : null);
const selectedGroup = computed<GroupId | null>(() => {
  if (subpage.value !== null) return isGroupVisible("sync-backup") ? "sync-backup" : null;
  const rawHash = route.hash.slice(1);
  const mapped = itemGroups[rawHash];
  if (mapped !== undefined && isGroupVisible(mapped)) return mapped;
  return mobile.value ? null : visibleGroups.value[0]?.id ?? null;
});
const consentId = computed(() => {
  const value = route.query.mcp_request;
  return typeof value === "string" && /^[A-Za-z0-9_-]{32}$/.test(value) ? value : undefined;
});
const heading = computed(() =>
  subpage.value === "storage"
    ? "附件存储"
    : subpage.value === "backup"
      ? "定期备份"
      : groups.value.find(group => group.id === selectedGroup.value)?.label ?? "设置",
);
const aiEntrySummary = computed(() => {
  if (hasAgentAccess.value && hasSemanticManagement.value) {
    return stateOf("agent-access") === "not_configured"
      ? "归档尚未配置 · 语义检索"
      : "AI 助手授权与语义检索";
  }
  if (hasAgentAccess.value) {
    return stateOf("agent-access") === "not_configured" ? "归档尚未配置" : "AI 助手连接与授权范围";
  }
  return "语义检索：模型、外部 API 与索引状态";
});
const syncBackupEntrySummary = computed(() => {
  const parts: string[] = [];
  if (hasSyncDevices.value) {
    parts.push(
      stateOf("device-revocation") === "not_configured"
        ? "归档尚未配置"
        : loading.value
          ? "正在读取设备…"
          : `${String(devices.value.length)} 台电脑已配对`,
    );
  }
  if (hasObjectStorage.value && hasRemoteBackup.value) parts.push("附件存储与定期备份");
  else if (hasObjectStorage.value) parts.push("附件存储");
  else if (hasRemoteBackup.value) parts.push("定期备份");
  return parts.join(" · ");
});
const frame = ref<HTMLElement | null>(null);
const go = (group: GroupId | null): void => {
  const hash =
    group === null
      ? ""
      : group === "about" && hasServerUpdates.value
        ? "#updates"
        : `#${group}`;
  void router.push({ path: "/remote/settings", hash });
};
watch([() => route.hash, visibleGroups, () => capabilities.loaded, () => capabilities.authState], ([hash]) => {
  const rawHash = hash.slice(1);
  if (capabilities.loaded && capabilities.authState === "authenticated" &&
    ((subpage.value === "backup" && !hasRemoteBackup.value) ||
     (subpage.value === "storage" && !hasObjectStorage.value))) {
    void router.replace({ path: "/remote/settings", hash: "#security" });
    return;
  }
  // Locked/anonymous responses intentionally omit capabilities; they do not retire settings categories.
  if (capabilities.loaded && capabilities.authState === "authenticated" && rawHash !== "" && rawHash in itemGroups && isHashUnsupported(rawHash)) {
    const fallbackGroup = itemGroups[rawHash];
    const nextHash = fallbackGroup !== undefined && isGroupVisible(fallbackGroup)
      ? `#${fallbackGroup}`
      : visibleGroups.value[0]
        ? `#${visibleGroups.value[0].id}`
        : "";
    if (nextHash !== hash) void router.replace({ path: "/remote/settings", hash: nextHash });
    return;
  }
  void nextTick(() => {
    const scrollSectionHashes = new Set(["semantic", "remote", "diagnostics", "about"]);
    const target = subpage.value === null && scrollSectionHashes.has(rawHash)
      ? globalThis.document.getElementById(rawHash)
      : null;
    if (target !== null && typeof target.scrollIntoView === "function") target.scrollIntoView({ block: "start" });
    else if (frame.value && frame.value.getBoundingClientRect().top < 0) frame.value.scrollIntoView({ block: "start" });
  });
}, { immediate: true });

const sessions = ref<BrowserSessionSummary[]>([]);
const devices = ref<RemoteDeviceSummary[]>([]);
const loadError = ref<string | null>(null);
const totpCode = ref("");
const openRemoteConfig = (item: "object-storage" | "backup"): void => { void router.push({ path: "/remote/settings", hash: item === "object-storage" ? "#storage" : "#backup" }); };
const pairingActive = ref(false);
const disablePassword = ref("");
const disableSecondFactor = ref("");
const enrollPassword = ref("");
const busy = ref(false);
const loading = ref(true);
const totpExpanded = ref(false);
const removedSessions = new Set<string>();
const removedDevices = new Set<string>();
type Detail = { kind: "session"; item: BrowserSessionSummary } | { kind: "device"; item: RemoteDeviceSummary };
const detail = ref<Detail | null>(null);
const confirmation = ref<Detail | null>(null);
const canRevoke = (target: Detail): boolean => target.kind === "device"
  ? target.item.status === "active" && devices.value.some(device => device.id === target.item.id)
  : !target.item.current;
const confirmAll = ref(false);
const sessionName = (session: BrowserSessionSummary): string => {
  const info = session.client_info;
  if (!info) return "未记录设备";
  if (info.model) return info.model;
  if (info.platform === "iOS") return info.device_type === "tablet" ? "iPad" : "iPhone";
  const kind = info.device_type === "mobile" ? "手机" : info.device_type === "tablet" ? "平板" : "电脑";
  return info.platform ? `${info.platform} ${kind}` : "未记录设备";
};
const deviceName = (device: RemoteDeviceSummary): string => device.client_info?.computer_name ?? device.display_name;
const detailName = (target: Detail): string => target.kind === "session" ? sessionName(target.item) : deviceName(target.item);
const detailFields = computed(() => {
  if (detail.value === null) return [];
  const target = detail.value;
  if (target.kind === "session") return [
    ["浏览器", target.item.client_info?.browser ?? "未记录"],
    ["系统", target.item.client_info?.platform ?? "未记录"],
    ["设备型号", target.item.client_info?.model ?? "浏览器未提供"],
    ["登录时间", formatDateTimeSeparator(target.item.created_at)],
    ["最近活跃", formatDateTimeSeparator(target.item.last_seen_at)],
    ["闲置到期", formatDateTimeSeparator(target.item.idle_expires_at)],
    ["最晚到期", formatDateTimeSeparator(target.item.absolute_expires_at)],
  ];
  return [
    ["电脑名", target.item.client_info?.computer_name ?? "采集端尚未上报"],
    ["系统", target.item.client_info?.platform ?? "未记录"],
    ["客户端", target.item.client_info?.client_name === "chat-archive" ? "聊册桌面端" : target.item.client_info?.client_name ?? "未记录"],
    ["配对名称", target.item.display_name],
    ["配对时间", formatDateTimeSeparator(target.item.created_at)],
    ["最近连接", target.item.last_seen_at === null ? "尚未连接" : formatDateTimeSeparator(target.item.last_seen_at)],
  ];
});

const totpEnabled = computed(() => stateOf("totp") === "available");
const failureText = computed(() => auth.failure?.message ?? null);
const computerPaired = async (): Promise<void> => { capabilities.loaded = false; await capabilities.load(api); await refresh(); };

const refresh = async (): Promise<void> => {
  try {
    const [sessionPage, devicePage] = await Promise.all([
      stateOf("browser-session") === "available" ? api.listBrowserSessions() : Promise.resolve({ items: [] }),
      stateOf("device-revocation") === "available" ? api.listRemoteDevices() : Promise.resolve({ items: [] }),
    ]);
    sessions.value = sessionPage.items.filter(item => !removedSessions.has(item.id))
      .sort((left, right) => Number(right.current) - Number(left.current) || right.last_seen_at - left.last_seen_at);
    devices.value = devicePage.items.filter(item => item.status === "active" && !removedDevices.has(item.id));
    if (detail.value?.kind === "device" && !canRevoke(detail.value)) detail.value = null;
    if (confirmation.value?.kind === "device" && !canRevoke(confirmation.value)) confirmation.value = null;
    loadError.value = null;
  } catch (error: unknown) {
    loadError.value = errorMessage(error, "会话与设备列表暂时读不到。");
  } finally { loading.value = false; }
};

onMounted(() => {
  if (auth.quickUnlockIntro) auth.dismissQuickUnlockIntro();
  void refresh();
  void recordBrowserClientInfo(api).then(recorded => { if (recorded) return refresh(); });
});

/**
 * 撤销类操作全部经这里。
 *
 * 从前它们没有任何 catch，也不写 `loadError`——一次被拒的撤销就是彻底的静默
 * 无操作，界面上唯一的错误出口在 `refresh()` 里，而那时根本走不到。
 */
const attempt = async (action: () => Promise<void>, whatFailed: string): Promise<boolean> => {
  if (busy.value) return false;
  busy.value = true;
  try {
    await action();
    loadError.value = null;
    return true;
  } catch (error: unknown) {
    loadError.value = errorMessage(error, whatFailed);
    return false;
  } finally {
    busy.value = false;
  }
};

const requestRevoke = (): void => {
  const target = detail.value;
  if (target === null || !canRevoke(target)) return;
  confirmation.value = target;
  detail.value = null;
};
const revokeSelected = async (): Promise<void> => {
  const target = confirmation.value;
  if (target === null || !canRevoke(target)) return;
  const success = await attempt(
    () => target.kind === "session" ? api.revokeBrowserSession(target.item.id) : api.revokeRemoteSyncDevice(target.item.id),
    "撤销没有成功，请稍后重试。",
  );
  if (!success) return;
  if (target.kind === "session") {
    removedSessions.add(target.item.id);
    sessions.value = sessions.value.filter(item => item.id !== target.item.id);
  } else {
    removedDevices.add(target.item.id);
    devices.value = devices.value.filter(item => item.id !== target.item.id);
  }
  confirmation.value = null;
  await refresh();
};

const revokeAll = async (): Promise<void> => {
  if (!(await attempt(() => api.revokeAllBrowserSessions().then(() => undefined), "退出所有设备没有成功。"))) {
    return;
  }
  // 包括当前这一条，所以接下来必然是未登录状态。
  await auth.signOut(api);
  await router.replace("/login");
};

const signOut = async (): Promise<void> => {
  await auth.signOut(api);
  await router.replace("/login");
};

const startEnrollment = async (): Promise<void> => {
  if (enrollPassword.value === "") return;
  let ok = await auth.beginTotpEnrollment(api, enrollPassword.value);
  if (!ok && auth.failure?.code === "REMOTE_REAUTH_FRESH_REQUIRED" && reauth.enabled) {
    auth.clearFailure();
    const verified = await reauth.confirmFreshManage(api);
    if (verified) {
      ok = await auth.beginTotpEnrollment(api, enrollPassword.value);
    } else if (reauth.failure !== null) {
      loadError.value = reauth.failure.message;
    }
  }
  if (ok) enrollPassword.value = "";
};

const enableTotp = async (): Promise<void> => {
  if (totpCode.value.trim() === "") return;
  let ok = await auth.enableTotp(api, totpCode.value);
  if (!ok && auth.failure?.code === "REMOTE_REAUTH_FRESH_REQUIRED" && reauth.enabled) {
    auth.clearFailure();
    const verified = await reauth.confirmFreshManage(api);
    if (verified) {
      ok = await auth.enableTotp(api, totpCode.value);
    } else if (reauth.failure !== null) {
      loadError.value = reauth.failure.message;
    }
  }
  if (ok) totpCode.value = "";
};

const disableTotp = async (): Promise<void> => {
  if (disablePassword.value === "" || disableSecondFactor.value.trim() === "") return;
  const runDisable = async (): Promise<void> => {
    await api.disableTotp(disablePassword.value, disableSecondFactor.value.trim());
    disablePassword.value = "";
    disableSecondFactor.value = "";
    auth.reset();
    capabilities.loaded = false;
    await capabilities.load(api);
  };
  try {
    await runDisable();
  } catch (error: unknown) {
    if (error instanceof ArchiveApiError && error.code === "REMOTE_REAUTH_FRESH_REQUIRED" && reauth.enabled) {
      const verified = await reauth.confirmFreshManage(api);
      if (verified) {
        try {
          await runDisable();
          return;
        } catch (retryError: unknown) {
          loadError.value = errorMessage(retryError, "解绑失败。");
          return;
        }
      }
      loadError.value = reauth.failure?.message ?? errorMessage(error, "解绑失败。");
      return;
    }
    loadError.value = errorMessage(error, "解绑失败。");
  }
};
</script>
<template>
  <AppShell
    v-slot="{ workspaceAccountId, openAccountSwitcher }"
    variant="app"
    mode="remote"
    :account-name="undefined"
  >
    <section
      ref="frame"
      class="settings-page remote-settings-frame"
    >
      <nav
        class="settings-sidebar"
        aria-label="设置分类"
      >
        <h1 class="settings-sidebar-title">
          设置
        </h1>
        <button
          v-for="group in visibleGroups"
          :key="group.id"
          class="settings-group-button"
          :class="{ 'is-current': selectedGroup === group.id }"
          :aria-current="selectedGroup === group.id ? 'page' : undefined"
          type="button"
          @click="go(group.id)"
        >
          {{ group.label }}<span
            v-if="group.id === 'about' && serverUpdateBadgeVersion !== null"
            class="remote-settings-update-dot"
            data-testid="remote-settings-update-dot"
            aria-hidden="true"
          />
        </button>
      </nav>
      <div class="settings-workspace">
        <header class="settings-workspace-header remote-settings-header">
          <button
            v-if="subpage !== null || (mobile && selectedGroup !== null)"
            class="settings-back"
            type="button"
            :aria-label="subpage !== null ? '返回同步与备份' : '返回设置首页'"
            data-testid="remote-settings-back"
            @click="go(subpage !== null ? 'sync-backup' : null)"
          >
            ‹
          </button>
          <component :is="mobile ? 'h1' : 'h2'">
            {{ heading }}
          </component>
        </header>
        <div class="settings-workspace-scroll remote-settings-content">
          <AppNotice
            v-if="loadError !== null"
            tone="danger"
            layout="bar"
            class="remote-settings-notice"
          >
            {{ loadError }}
            <template #actions>
              <AppAction
                variant="secondary"
                type="button"
                @click="refresh"
              >
                重新加载
              </AppAction>
            </template>
          </AppNotice>
          <AppNotice
            v-if="failureText !== null"
            tone="danger"
            layout="inline"
            class="remote-settings-notice"
          >
            {{ failureText }}
          </AppNotice>
          <section
            v-if="auth.recoveryCodes.length > 0"
            class="settings-list remote-recovery-codes"
            data-testid="settings-recovery-codes"
          >
            <p>这 {{ auth.recoveryCodes.length }} 个恢复码<strong>只显示这一次</strong>，请保存在这台设备之外。</p>
            <ul
              class="auth-recovery-codes"
              data-feedback-mask="recovery-code"
            >
              <li
                v-for="code in auth.recoveryCodes"
                :key="code"
              >
                <code>{{ code }}</code>
              </li>
            </ul>
          </section>

          <section
            v-show="selectedGroup === null"
            data-testid="remote-settings-home"
            class="remote-settings-home"
          >
            <p class="remote-settings-caption">
              管理登录安全、外观、AI 与同步备份。
            </p>
            <div class="settings-list">
              <button
                v-for="group in visibleGroups"
                :key="group.id"
                class="remote-settings-entry"
                type="button"
                :data-testid="`settings-entry-${group.id}`"
                @click="go(group.id)"
              >
                <span><strong>{{ group.label }}</strong>
                  <small v-if="group.id === 'security'">{{ loading ? '正在读取登录设备…' : `${sessions.length} 个登录设备` }}</small>
                  <small v-else-if="group.id === 'appearance'">页面风格与深浅模式</small>
                  <small v-else-if="group.id === 'ai'">{{ aiEntrySummary }}</small>
                  <small v-else-if="group.id === 'sync-backup'">{{ syncBackupEntrySummary }}</small>
                  <small v-else-if="group.id === 'about'">
                    {{ serverUpdateBadgeVersion !== null
                      ? `发现新版本 v${serverUpdateBadgeVersion}`
                      : hasServerUpdates
                        ? '服务更新、版本与开源答谢'
                        : '版本、许可证与答谢' }}
                  </small>
                </span><span
                  class="remote-settings-chevron"
                  aria-hidden="true"
                >›</span>
              </button>
            </div>
            <AppAction
              class="button secondary remote-settings-sign-out"
              variant="secondary"
              type="button"
              :disabled="auth.busy || busy"
              data-feedback-action="退出登录"
              @click="signOut"
            >
              退出登录
            </AppAction>
          </section>

          <section
            v-if="stateOf('totp') !== 'unsupported'"
            v-show="selectedGroup === 'security' || auth.enrollment !== null"
            class="settings-group remote-security-panel"
          >
            <h3 class="settings-group-title">
              登录保护
            </h3>
            <div class="settings-list">
              <div class="settings-row">
                <div class="settings-row-copy">
                  <strong>两步验证</strong>
                </div>
                <span
                  class="status-badge"
                  :class="totpEnabled ? 'is-safe' : 'is-neutral'"
                >{{ totpEnabled ? '已开启' : '未开启' }}</span>
                <AppAction
                  class="text-action"
                  type="button"
                  :aria-expanded="totpExpanded"
                  aria-controls="remote-totp-controls"
                  data-testid="settings-totp-manage"
                  @click="totpExpanded = !totpExpanded"
                >
                  {{ totpExpanded ? '收起' : '管理' }}
                </AppAction>
              </div>
              <div
                v-show="totpExpanded || auth.enrollment !== null"
                id="remote-totp-controls"
                class="remote-auth-controls"
              >
                <template v-if="totpEnabled">
                  <p class="action-note">
                    解绑需要登录口令以及两步验证码或恢复码，恢复码会同时作废。
                  </p>
                  <form
                    class="auth-form"
                    @submit.prevent="disableTotp"
                  >
                    <label
                      class="auth-label"
                      for="settings-disable-password"
                    >登录口令</label>
                    <input
                      id="settings-disable-password"
                      v-model="disablePassword"
                      type="password"
                      autocomplete="current-password"
                    >
                    <label
                      class="auth-label"
                      for="settings-disable-second-factor"
                    >两步验证码或恢复码</label>
                    <input
                      id="settings-disable-second-factor"
                      v-model="disableSecondFactor"
                      type="text"
                      autocomplete="one-time-code"
                      placeholder="6 位验证码或恢复码"
                    >
                    <AppAction
                      data-feedback-action="解绑两步验证"
                      class="button secondary"
                      variant="secondary"
                      type="submit"
                      :disabled="disablePassword === '' || disableSecondFactor.trim() === ''"
                    >
                      解绑两步验证
                    </AppAction>
                  </form>
                </template>
                <template v-else>
                  <p class="action-note">
                    用验证器为登录增加一道保护。
                  </p>
                  <template v-if="auth.enrollment === null">
                    <form
                      class="auth-form"
                      @submit.prevent="startEnrollment"
                    >
                      <label
                        class="auth-label"
                        for="settings-enroll-password"
                      >登录口令</label>
                      <input
                        id="settings-enroll-password"
                        v-model="enrollPassword"
                        type="password"
                        autocomplete="current-password"
                        aria-describedby="settings-enroll-note"
                      >
                      <p
                        id="settings-enroll-note"
                        class="action-note auth-note"
                      >
                        输入登录口令以绑定验证器。
                      </p>
                      <AppAction
                        data-feedback-action="开始绑定"
                        class="button primary"
                        variant="primary"
                        type="submit"
                        :disabled="auth.busy || enrollPassword === ''"
                      >
                        开始绑定
                      </AppAction>
                    </form>
                  </template>
                  <template v-else>
                    <QrCode
                      :value="auth.enrollment.otpauth_uri"
                      label="两步验证绑定二维码"
                      data-feedback-mask="authentication-secret"
                    />
                    <p class="action-note">
                      扫不了自己的屏幕时，
                      <AppAction
                        :href="auth.enrollment.otpauth_uri"
                        data-feedback-mask="authentication-secret"
                        variant="inline"
                      >
                        点这里唤起验证器
                      </AppAction>，
                      或手工录入密钥：
                    </p>
                    <p
                      class="auth-secret"
                      data-feedback-mask="authentication-secret"
                    >
                      <code>{{ auth.enrollment.secret }}</code>
                    </p>
                    <form
                      class="auth-form"
                      @submit.prevent="enableTotp"
                    >
                      <label
                        class="auth-label"
                        for="settings-totp"
                      >回填一个当前验证码</label>
                      <input
                        id="settings-totp"
                        v-model="totpCode"
                        type="text"
                        inputmode="numeric"
                        autocomplete="one-time-code"
                      >
                      <AppAction
                        data-feedback-action="确认开启两步验证"
                        class="button primary"
                        variant="primary"
                        type="submit"
                        :disabled="auth.busy || totpCode.trim() === ''"
                      >
                        确认开启
                      </AppAction>
                    </form>
                  </template>
                </template>
              </div>
            </div>
          </section>

          <RemoteReauthSection
            v-if="stateOf('browser-session') === 'available'"
            v-show="selectedGroup === 'security'"
          />

          <section
            v-show="selectedGroup === 'security'"
            data-testid="remote-settings-security"
            class="settings-group"
          >
            <h3 class="settings-group-title">
              已登录设备 · {{ sessions.length }}
            </h3>
            <p
              v-if="loading"
              class="remote-settings-caption"
              role="status"
            >
              正在读取登录设备…
            </p>
            <ul
              v-else-if="sessions.length > 0"
              class="settings-list auth-list remote-device-list"
            >
              <li
                v-for="session in sessions"
                :key="session.id"
                class="auth-list-row remote-device-row"
                data-testid="login-device-row"
              >
                <DeviceInfoIcon :kind="session.client_info?.device_type ?? 'unknown'" />
                <div class="remote-device-copy">
                  <div class="remote-device-title">
                    <strong data-feedback-mask="device-info">{{ sessionName(session) }}</strong>
                    <span
                      v-if="session.current"
                      class="status-badge is-neutral"
                    >本机</span>
                  </div>
                  <small data-feedback-mask="device-info">{{ [session.client_info?.browser, session.client_info?.platform].filter(Boolean).join(' · ') }}{{ session.client_info ? ' · ' : '' }}{{ formatDateTimeSeparator(session.last_seen_at) }} 活跃</small>
                </div>
                <button
                  class="remote-device-detail"
                  type="button"
                  :aria-label="`${sessionName(session)}详情`"
                  data-feedback-mask="device-info"
                  @click="detail = { kind: 'session', item: session }"
                >
                  ›
                </button>
              </li>
            </ul>
            <p
              v-else-if="loadError === null"
              class="remote-settings-caption"
            >
              暂无登录设备
            </p>
            <div class="remote-settings-actions">
              <AppAction
                class="button secondary"
                variant="secondary"
                type="button"
                :disabled="auth.busy || busy"
                data-feedback-action="退出登录"
                @click="signOut"
              >
                退出登录
              </AppAction>
              <AppAction
                class="button secondary danger"
                variant="secondary"
                type="button"
                :disabled="auth.busy || busy"
                data-feedback-action="退出所有设备"
                @click="confirmAll = true"
              >
                退出所有设备
              </AppAction>
            </div>
          </section>

          <AppearanceSettingsPanel
            v-if="selectedGroup === 'appearance'"
            id="appearance"
          />

          <div
            v-if="selectedGroup === 'ai' && hasAgentAccess"
            id="agent-access"
            class="settings-group remote-settings-section"
          >
            <AgentAccessSection
              :local="false"
              :configured="stateOf('agent-access') === 'available'"
              :workspace-account-id="workspaceAccountId"
              :open-account-switcher="openAccountSwitcher"
              :consent-id="consentId"
              :addition-ticket="typeof route.query.mcp_add === 'string' ? route.query.mcp_add : undefined"
            />
          </div>
          <section
            v-if="selectedGroup === 'ai' && hasSemanticManagement"
            id="semantic"
            class="settings-group"
            data-testid="remote-settings-semantic"
          >
            <SemanticSettingsPanel />
          </section>

          <section
            v-if="hasSyncDevices"
            v-show="selectedGroup === 'sync-backup' && subpage === null"
            id="devices"
            data-testid="remote-settings-devices"
            class="settings-group remote-pairing-panel"
          >
            <h3
              v-if="stateOf('pairing-code') !== 'available'"
              class="settings-group-title"
            >
              同步设备
            </h3>
            <ServerPairingCard
              v-if="stateOf('pairing-code') === 'available'"
              @paired="computerPaired"
              @active="pairingActive = $event"
            />
            <p
              v-if="stateOf('device-revocation') === 'not_configured'"
              class="info-note"
            >
              <AppAction
                class="button"
                to="/setup"
                variant="secondary"
              >
                完成首次设置
              </AppAction>
            </p>
            <p
              v-else-if="loading"
              class="remote-settings-caption"
              role="status"
            >
              正在读取同步设备…
            </p>
            <ul
              v-else-if="!pairingActive && devices.length > 0"
              class="settings-list auth-list remote-device-list"
            >
              <li
                v-for="device in devices"
                :key="device.id"
                class="auth-list-row remote-device-row"
                data-testid="sync-device-row"
              >
                <DeviceInfoIcon
                  kind="desktop"
                  sync
                />
                <button
                  class="remote-device-copy remote-device-detail"
                  type="button"
                  :aria-label="`${deviceName(device)}详情`"
                  data-feedback-mask="device-info"
                  @click="detail = { kind: 'device', item: device }"
                >
                  <strong data-feedback-mask="device-info">{{ deviceName(device) }}</strong>
                  <small data-feedback-mask="device-info">{{ device.client_info?.platform ? `${device.client_info.platform} · ` : '' }}{{ device.last_seen_at === null ? '尚未连接' : `${formatDateTimeSeparator(device.last_seen_at)} 连接` }}</small>
                </button>
                <span class="remote-device-state">在用</span>
                <button
                  class="remote-device-revoke"
                  type="button"
                  :disabled="busy"
                  title="停止该电脑同步，已上传记录保留"
                  :aria-label="`撤销 ${deviceName(device)}`"
                  data-feedback-mask="device-info"
                  @click="confirmation = { kind: 'device', item: device }"
                >
                  撤销
                </button>
              </li>
            </ul>
            <p
              v-else-if="!pairingActive && loadError === null"
              class="remote-settings-caption"
            >
              没有已配对的同步设备
            </p>
          </section>

          <div
            v-if="selectedGroup === 'sync-backup' && subpage === null && hasStorageOrBackup"
            id="remote"
            class="remote-settings-section"
          >
            <RemoteSettingsSummary
              mode="browser"
              :shows-object-storage="hasObjectStorage"
              :shows-backup="hasRemoteBackup"
              @open="openRemoteConfig"
            />
          </div>
          <section
            v-if="selectedGroup === 'sync-backup' && subpage === 'storage' && hasObjectStorage"
            class="settings-group"
            data-testid="remote-settings-storage"
          >
            <ObjectStorageSettingsPanel mode="browser" />
          </section>
          <section
            v-if="selectedGroup === 'sync-backup' && subpage === 'backup' && hasRemoteBackup"
            data-testid="remote-settings-backup"
            class="settings-group remote-backup-panel"
          >
            <BackupSettingsPanel :mode="stateOf('backup-management') === 'available' ? 'browser' : 'status'" />
          </section>

          <section
            v-if="selectedGroup === 'about' && hasServerUpdates"
            id="updates"
            class="settings-group"
            data-testid="remote-settings-updates"
          >
            <h3 class="settings-group-title">
              服务更新
            </h3>
            <ServerUpdateSettingsPanel />
          </section>
          <RemoteDiagnosticsSection v-if="selectedGroup === 'about' && stateOf('browser-session') === 'available'" />
          <AboutSection v-if="selectedGroup === 'about'" />
        </div>
      </div>
    </section>

    <SettingsConfirm
      v-if="detail !== null"
      dismissible
      :title="detailName(detail)"
      @close="detail = null"
    >
      <dl
        class="remote-device-facts"
      >
        <template
          v-for="[label, value] in detailFields"
          :key="label"
        >
          <dt>{{ label }}</dt><dd data-feedback-mask="device-info">
            {{ value }}
          </dd>
        </template>
      </dl>
      <p
        v-if="detail.kind === 'session' && detail.item.current"
        class="action-note"
      >
        当前登录用“退出登录”结束。
      </p>
      <template #actions>
        <AppAction
          class="button secondary"
          variant="secondary"
          type="button"
          @click="detail = null"
        >
          关闭
        </AppAction>
        <AppAction
          v-if="canRevoke(detail)"
          class="button secondary danger"
          variant="secondary"
          type="button"
          :disabled="busy"
          data-testid="device-detail-revoke"
          @click="requestRevoke"
        >
          撤销此设备
        </AppAction>
      </template>
    </SettingsConfirm>
    <SettingsConfirm
      v-if="confirmation !== null"
      :busy="busy"
      :title="`撤销“${detailName(confirmation)}”？`"
      @close="confirmation = null"
    >
      <p>{{ confirmation.kind === 'device' ? '需要重新配对才能继续上传，已上传记录会保留。' : '该浏览器需要重新登录。' }}</p>
      <AppNotice
        v-if="loadError !== null"
        tone="danger"
        layout="inline"
      >
        {{ loadError }}
      </AppNotice>
      <template #actions>
        <AppAction
          class="button secondary"
          variant="secondary"
          type="button"
          :disabled="busy"
          @click="confirmation = null"
        >
          取消
        </AppAction>
        <AppAction
          class="button secondary danger"
          variant="secondary"
          type="button"
          :disabled="busy"
          data-testid="device-confirm-revoke"
          @click="revokeSelected"
        >
          {{ busy ? '正在撤销…' : '确认撤销' }}
        </AppAction>
      </template>
    </SettingsConfirm>
    <SettingsConfirm
      v-if="confirmAll"
      :busy="busy"
      title="退出所有登录设备？"
      @close="confirmAll = false"
    >
      <p>包括当前登录，所有浏览器都需要重新登录。同步电脑的配对不受影响。</p>
      <AppNotice
        v-if="loadError !== null"
        tone="danger"
        layout="inline"
      >
        {{ loadError }}
      </AppNotice>
      <template #actions>
        <AppAction
          class="button secondary"
          variant="secondary"
          type="button"
          :disabled="busy"
          @click="confirmAll = false"
        >
          取消
        </AppAction>
        <AppAction
          class="button secondary danger"
          variant="secondary"
          type="button"
          :disabled="busy"
          @click="revokeAll"
        >
          确认退出所有登录设备
        </AppAction>
      </template>
    </SettingsConfirm>
  </AppShell>
</template>

<style scoped>
.remote-settings-section {
  scroll-margin-top: 12px;
}
.remote-device-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  color: var(--accent-ink);
  font-size: 13px;
}
.remote-device-state::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}
.remote-device-revoke {
  min-height: 44px;
  border: 0;
  border-radius: 10px;
  padding: 4px 8px;
  background: none;
  color: var(--ink-soft);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.remote-device-revoke:hover {
  background: var(--danger-bg);
  color: var(--danger);
}
.remote-device-row {
  flex-wrap: wrap;
}
.remote-device-copy {
  flex: 1;
  min-width: 60px;
}
.remote-device-revoke:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
.remote-pairing-panel {
  box-sizing: border-box;
  padding: 20px 24px;
  border: 1px solid var(--rule);
  border-radius: 14px;
  background: var(--surface);
}
.remote-pairing-panel .settings-list {
  border: 0;
  background: transparent;
  margin-top: 12px;
}
.remote-pairing-panel .remote-device-row {
  padding: 10px 0;
  min-height: 56px;
  flex-wrap: nowrap;
  gap: 8px;
  border-top: 1px solid var(--rule-soft);
}
.remote-pairing-panel .remote-device-detail {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  flex: 1;
  width: auto;
  min-width: 0;
  max-width: none;
  padding: 0;
  text-align: left;
}
.remote-pairing-panel .remote-device-copy strong {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.remote-pairing-panel .remote-device-copy small {
  font-weight: 400;
  font-size: 12px;
}
.remote-pairing-panel .remote-device-revoke {
  flex: none;
}
.remote-pairing-panel .remote-device-state {
  flex: none;
}
.remote-settings-update-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-left: 6px;
  border-radius: 50%;
  background: var(--danger);
  vertical-align: middle;
}
@media (max-width: 600px) {
  .remote-pairing-panel {
    padding: 16px;
  }
}
</style>
