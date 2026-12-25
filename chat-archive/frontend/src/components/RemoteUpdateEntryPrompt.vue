<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import { Settings } from "@lucide/vue";
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";

import type { ServerUpdateStatus, UpdateCheckTrigger } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import brandMark from "@/assets/brand/liaoji-mark.svg";
import { useModalFocus } from "@/composables/useModalFocus";
import {
  dismissRemoteUpdateBubble,
  dismissRemoteUpdateReminder,
  isServerUpdatePostponed,
  REMOTE_UPDATE_REMINDER_POSTPONE_MS,
  remoteReminderVersion,
  remoteUpdateBubbleWasDismissed,
  remoteUpdateReminderWasDismissed,
} from "@/lib/remoteUpdateReminder";
import { formatBytes } from "@/utils/format";

// 一个页面生命周期只投递一次 startup，避免路由切换重复触发（与本地 UpdateEntryPrompt 同形）。
const STARTUP_POSTED_KEY = ["remote-update-entry-startup-posted"] as const;
const STATUS_QUERY_KEY = ["remote-server-updates-status"] as const;
const ACTIVE_PHASES = new Set<ServerUpdateStatus["phase"]>([
  "checking",
  "downloading",
  "snapshotting",
  "draining",
  "restarting",
  "host_upgrading",
]);

const props = defineProps<{
  to: string;
  current: boolean;
}>();

const api = useArchiveApi();
const router = useRouter();
const route = useRoute();
const queryClient = useQueryClient();

const statusQuery = useQuery({
  queryKey: STATUS_QUERY_KEY,
  queryFn: (): Promise<ServerUpdateStatus> => api.getRemoteUpdateStatus(),
  retry: false,
  staleTime: 30_000,
  refetchInterval: (query) => {
    const data = query.state.data;
    return data !== undefined && ACTIVE_PHASES.has(data.phase) ? 1_500 : 60_000;
  },
});

const status = computed(() => statusQuery.data.value);
const canCheck = computed(
  () => status.value?.configured === true && status.value.auto_check_enabled,
);
const version = computed(() => remoteReminderVersion(status.value));
const isApplying = computed(
  () =>
    status.value !== undefined &&
    ACTIVE_PHASES.has(status.value.phase) &&
    status.value.phase !== "checking",
);
const hasUpdate = computed(() => version.value !== null && !isApplying.value);

const offerChannelLabel = computed(() => {
  const ch = status.value?.offer_channel;
  if (ch === "preview") return " · 预览版";
  if (ch === "stable") return " · 正式版";
  return "";
});

const offerSizeText = computed(() => {
  const size = status.value?.offer_size ?? null;
  return size !== null && size > 0 ? ` · 约 ${formatBytes(size)}` : "";
});

const updateKindSummary = computed(() => {
  const kind = status.value?.update_kind;
  if (kind === "quick") return "支持应用层热更新，更新前会自动备份。";
  if (kind === "full_host") return "包含运行环境更新，可通过宿主机助手升级。";
  if (kind === "full_cli" || kind === "immutable_manual") {
    return "包含运行环境更新，需在服务器终端升级。";
  }
  return "前往「设置 → 服务更新」查看并确认更新。";
});

const postCheck = (trigger: UpdateCheckTrigger): void => {
  if (!canCheck.value) return;
  api.checkRemoteUpdates(trigger).then(
    (next) => queryClient.setQueryData(STATUS_QUERY_KEY, next),
    () => undefined,
  );
};

watch(
  canCheck,
  (ready) => {
    if (!ready || queryClient.getQueryData(STARTUP_POSTED_KEY) === true) return;
    queryClient.setQueryDefaults(STARTUP_POSTED_KEY, { gcTime: Infinity });
    queryClient.setQueryData(STARTUP_POSTED_KEY, true);
    postCheck("startup");
  },
  { immediate: true },
);

const modalOpen = ref(false);
const bubbleOpen = ref(false);
const postponing = ref(false);

const postpone = async (): Promise<boolean> => {
  if (postponing.value) return false;
  const target = version.value;
  if (target === null) return false;
  postponing.value = true;
  try {
    const next = await api.postponeRemoteUpdateReminder(target);
    const now = Date.now();
    const serverStart =
      typeof next.postponed_until === "number"
        ? next.postponed_until - REMOTE_UPDATE_REMINDER_POSTPONE_MS
        : now;
    // 远程服务端时钟可能略快于本机浏览器；本机暂缓锚点不超过 Date.now()，避免立刻判成超窗重弹。
    dismissRemoteUpdateReminder(target, Math.min(serverStart, now));
    queryClient.setQueryData(STATUS_QUERY_KEY, next);
    modalOpen.value = false;
    bubbleOpen.value = !remoteUpdateBubbleWasDismissed(target);
    return true;
  } catch {
    // 即使后端暂不可达，也在本机记下 24 小时暂缓，避免关不掉弹窗。
    dismissRemoteUpdateReminder(target);
    modalOpen.value = false;
    bubbleOpen.value = !remoteUpdateBubbleWasDismissed(target);
    return true;
  } finally {
    postponing.value = false;
  }
};

const { container: dialog, initial, onKeydown } = useModalFocus(modalOpen, () => {
  void postpone();
});
void dialog;
void initial;

const evaluateReminder = (nextVersion: string | null, applying: boolean): void => {
  if (route.path === props.to && (route.hash === "#updates" || route.hash === "#about")) {
    modalOpen.value = false;
    bubbleOpen.value = false;
    return;
  }
  if (nextVersion === null || applying) {
    modalOpen.value = false;
    bubbleOpen.value = false;
    return;
  }
  const serverPostponed = isServerUpdatePostponed(status.value, nextVersion);
  if (!serverPostponed && !remoteUpdateReminderWasDismissed(nextVersion)) {
    modalOpen.value = true;
    bubbleOpen.value = false;
    return;
  }
  modalOpen.value = false;
  bubbleOpen.value = !remoteUpdateBubbleWasDismissed(nextVersion);
};

watch(
  [
    version,
    isApplying,
    () => status.value?.postponed_version,
    () => status.value?.postponed_until,
    () => route.fullPath,
  ],
  ([nextVersion, applying]) => evaluateReminder(nextVersion, applying),
  { immediate: true },
);

const onReturn = (trigger: UpdateCheckTrigger): void => {
  postCheck(trigger);
  if (!modalOpen.value) {
    evaluateReminder(version.value, isApplying.value);
  }
};
const onFocus = (): void => onReturn("focus");
const onOnline = (): void => onReturn("online");
const onVisibility = (): void => {
  if (globalThis.document.visibilityState === "visible") onReturn("visible");
};

onMounted(() => {
  globalThis.addEventListener("focus", onFocus);
  globalThis.addEventListener("online", onOnline);
  globalThis.document.addEventListener("visibilitychange", onVisibility);
});
onBeforeUnmount(() => {
  globalThis.removeEventListener("focus", onFocus);
  globalThis.removeEventListener("online", onOnline);
  globalThis.document.removeEventListener("visibilitychange", onVisibility);
});

const closeBubble = (): void => {
  const target = version.value;
  if (target !== null) dismissRemoteUpdateBubble(target);
  bubbleOpen.value = false;
};

const goToUpdates = (): void => {
  closeBubble();
  modalOpen.value = false;
  void router.push(`${props.to}#updates`);
};
</script>

<template>
  <div class="update-entry">
    <RouterLink
      data-feedback-action="设置"
      class="topbar-settings topbar-icon"
      :to="to"
      title="设置"
      :aria-current="current ? 'page' : undefined"
      @click="closeBubble"
    >
      <Settings
        :size="18"
        :stroke-width="1.8"
        aria-hidden="true"
      />
      <span class="topbar-icon-label">设置</span>
      <span
        v-if="hasUpdate"
        class="update-entry-dot"
        data-testid="remote-update-entry-dot"
        aria-label="服务端有新版本"
      />
    </RouterLink>

    <aside
      v-if="bubbleOpen && version !== null"
      class="update-entry-bubble"
      data-testid="remote-update-entry-bubble"
      role="status"
    >
      <div class="update-entry-bubble-head">
        <strong>服务端有新版本 v{{ version }}</strong>
        <button
          type="button"
          class="update-entry-bubble-close"
          aria-label="关闭更新提示"
          @click="closeBubble"
        >
          ×
        </button>
      </div>
      <div class="update-entry-bubble-foot">
        <span class="update-entry-bubble-hint">前往「设置 → 服务更新」</span>
        <AppAction
          class="update-entry-bubble-link"
          variant="inline"
          :to="`${to}#updates`"
          @click="closeBubble"
        >
          去更新 ›
        </AppAction>
      </div>
    </aside>
  </div>

  <Teleport to="body">
    <div
      v-if="modalOpen && version !== null"
      class="update-reminder-scrim"
    >
      <section
        ref="dialog"
        class="update-reminder"
        data-testid="remote-update-reminder-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="服务更新"
        tabindex="-1"
        @keydown="onKeydown"
      >
        <img
          class="update-reminder-mark"
          :src="brandMark"
          width="46"
          height="46"
          alt=""
          aria-hidden="true"
        >
        <strong>服务端有新版本 v{{ version }}</strong>
        <p>
          v{{ status?.current_version }} → v{{ version }}{{ offerChannelLabel }}{{ offerSizeText }}
        </p>
        <p>{{ updateKindSummary }}</p>

        <div class="update-reminder-actions">
          <AppAction
            ref="initial"
            class="button secondary update-reminder-later"
            variant="secondary"
            type="button"
            data-testid="remote-update-reminder-later"
            :disabled="postponing"
            @click="postpone"
          >
            {{ postponing ? "正在保存…" : "以后再说" }}
          </AppAction>
          <AppAction
            class="button primary update-reminder-primary"
            variant="primary"
            type="button"
            data-testid="remote-update-reminder-go"
            :disabled="postponing"
            @click="goToUpdates"
          >
            去更新
          </AppAction>
        </div>
      </section>
    </div>
  </Teleport>
</template>
