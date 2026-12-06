<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import { ChevronDown } from "@lucide/vue";
/**
 * 「正在同步中」——挂在 `AppShell` 顶栏任务槽里，任何页面都看得见且零布局位移（PSU-2.302）。
 *
 * 延续 PSU-2.107 承诺：「用户从哪个页面再进来，它其实都应该显示"正在同步中"，
 * 除非用户手动点击终止同步或者关闭了应用。」数据来自服务器（`listJobs` 轮询），
 * 刷新页面后仍在；默认以顶栏紧凑胶囊呈现，点击展开浮层查看完整进度与 ETA。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useQueryClient } from "@tanstack/vue-query";
import { useRouter } from "vue-router";

import { useArchiveApi } from "@/api/injection";
import { useVerificationProgress } from "@/composables/useVerificationProgress";
import { useActiveJobs } from "@/composables/activeJobs";
import { useAutoSyncStatus } from "@/composables/autoSyncStatus";
import { useOpenAutoSyncCycle } from "@/composables/useLocalAccountSwitch";
import { useOnboardingStore } from "@/stores/onboarding";
import { formatEta, stageProgressOf } from "@/utils/progressEta";
import { labelForSyncStage } from "@/utils/syncStage";
import { observeAutoSyncMedia, observeSyncMediaJobs } from "@/lib/syncMediaRefresh";

const api = useArchiveApi();
const queryClient = useQueryClient();
const store = useOnboardingStore();
const router = useRouter();

const accountId = computed(() => store.selectedSourceId);
const ownJobs = useActiveJobs(api, accountId);
const ownJob = ownJobs.runningSync;

const autoSync = useAutoSyncStatus(api);
const otherCycle = computed(() => {
  const cycle = autoSync.value?.current_cycle ?? null;
  return cycle !== null && cycle.account_id !== accountId.value ? cycle : null;
});
const otherJobs = useActiveJobs(
  api,
  computed(() => otherCycle.value?.account_id ?? null),
);
const otherJob = otherJobs.runningSync;
watch(() => [ownJobs.jobs.value, otherJobs.jobs.value], () => {
  observeSyncMediaJobs(queryClient, accountId.value, ownJobs.jobs.value);
  observeSyncMediaJobs(queryClient, otherCycle.value?.account_id ?? null, otherJobs.jobs.value);
}, { immediate: true });
watch(autoSync, status => {
  if (status !== null) observeAutoSyncMedia(queryClient, status.last_cycle);
}, { immediate: true });
const job = computed(() => ownJob.value ?? otherJob.value);
const verification = useVerificationProgress(job);
const otherAccountName = computed(() => {
  const cycle = otherCycle.value;
  if (ownJob.value !== null || otherJob.value === null || cycle === null) return null;
  return (
    store.accounts.find((item) => item.id === cycle.account_id)?.display_name ?? "另一个账号"
  );
});
const openAutoSyncCycle = useOpenAutoSyncCycle();

const detailsOpen = ref(false);
const host = ref<HTMLElement | null>(null);
watch(
  () => job.value?.id ?? null,
  (id) => {
    if (id === null) detailsOpen.value = false;
  },
);

const stageText = computed(() => {
  const current = job.value;
  if (current === null) return "";
  const prefix = current.trigger === "auto" ? "自动 · " : "";
  if (verification.value !== null) return prefix + verification.value.title;
  const stage = labelForSyncStage(current.stage);
  return stage === null
    ? `${prefix}正在同步到远程档案`
    : `${prefix}正在同步 · ${stage}`;
});

const progress = computed(() => (job.value === null ? null : stageProgressOf(job.value)));

const percent = computed<number | null>(() => {
  if (verification.value?.percent != null) return verification.value.percent;
  if (verification.value === null && progress.value !== null) return progress.value.percent;
  return null;
});

const pillLabel = computed(() => {
  const current = job.value;
  if (current === null) return "";
  const base = current.trigger === "auto" ? "自动同步" : "同步中";
  return percent.value !== null ? `${base} ${String(percent.value)}%` : `${base}…`;
});

const progressText = computed(() => {
  if (verification.value !== null) return verification.value.line;
  const current = job.value;
  if (current === null) return "";
  const count = new Intl.NumberFormat("zh-CN").format(current.progress_current);
  const here = progress.value;
  if (here === null) return `已送出 ${count} 项`;
  const done = new Intl.NumberFormat("zh-CN").format(here.done);
  const total = new Intl.NumberFormat("zh-CN").format(here.total);
  return `已送出 ${count} 项 · 本段 ${done} / 预计 ${total} 项（${String(here.percent)}%）`;
});

const etaText = computed(() => {
  if (verification.value !== null) return verification.value.elapsed;
  const here = progress.value;
  return here === null || here.etaSeconds === null
    ? null
    : `本段预计还需 ${formatEta(here.etaSeconds)}`;
});

const openSyncHealth = (): void => {
  detailsOpen.value = false;
  const cycle = otherCycle.value;
  if (otherAccountName.value !== null && cycle !== null) {
    void openAutoSyncCycle(cycle);
    return;
  }
  void router.push("/sync-health");
};

const toggleDetails = (): void => {
  detailsOpen.value = !detailsOpen.value;
};

const closeDetails = (): void => {
  detailsOpen.value = false;
};

const onDocumentPointerDown = (event: PointerEvent): void => {
  if (!detailsOpen.value) return;
  const target = event.target;
  if (target instanceof Node && host.value !== null && !host.value.contains(target)) {
    detailsOpen.value = false;
  }
};

const onDocumentKeyDown = (event: KeyboardEvent): void => {
  if (event.key === "Escape" && detailsOpen.value) {
    event.preventDefault();
    detailsOpen.value = false;
  }
};

onMounted(() => {
  globalThis.document.addEventListener("pointerdown", onDocumentPointerDown);
  globalThis.document.addEventListener("keydown", onDocumentKeyDown);
});

onBeforeUnmount(() => {
  globalThis.document.removeEventListener("pointerdown", onDocumentPointerDown);
  globalThis.document.removeEventListener("keydown", onDocumentKeyDown);
});

// 同步健康页自己就画着这张进度卡，顶栏胶囊在它上面再重复同样的数字只是噪声。
const onSyncPage = computed(() => router.currentRoute.value.path === "/sync-health");
const shown = computed(() => job.value !== null && !onSyncPage.value);
</script>

<template>
  <div
    v-if="shown"
    ref="host"
    class="task-pill-wrap"
  >
    <button
      class="task-pill-trigger is-active"
      type="button"
      aria-haspopup="dialog"
      :aria-expanded="detailsOpen ? 'true' : 'false'"
      :aria-label="detailsOpen ? '收起同步进度详情' : '展开同步进度详情'"
      data-testid="sync-banner-collapsed"
      data-feedback-unmask="sync-collapsed"
      @click="toggleDetails"
    >
      <span
        class="import-banner-spinner"
        aria-hidden="true"
      />
      <span class="task-pill-label">{{ pillLabel }}</span>
      <ChevronDown
        class="task-pill-chevron"
        :class="{ 'is-open': detailsOpen }"
        :size="14"
        :stroke-width="2"
        aria-hidden="true"
      />
      <span
        class="task-pill-track"
        aria-hidden="true"
      >
        <span
          class="task-pill-fill"
          :class="{ 'is-indeterminate': percent === null }"
          :style="percent !== null ? { width: `${String(percent)}%` } : undefined"
        />
      </span>
    </button>

    <div
      v-if="detailsOpen"
      class="task-pill-popover is-active"
      role="status"
      aria-live="polite"
      data-testid="sync-banner"
    >
      <div class="task-popover-head">
        <strong data-feedback-unmask="sync-stage">{{ stageText }}</strong>
        <span
          v-if="percent !== null"
          class="task-popover-percent"
        >{{ percent }}%</span>
      </div>
      <div
        class="task-popover-track"
        aria-hidden="true"
      >
        <div
          class="task-popover-fill"
          :class="{ 'is-indeterminate': percent === null }"
          :style="percent !== null ? { width: `${String(percent)}%` } : undefined"
        />
      </div>
      <div class="task-popover-meta">
        <!-- 账号名是个人信息：单独一个元素，**不**进录屏放行名单。 -->
        <span
          v-if="otherAccountName !== null"
          class="task-popover-account"
          data-feedback-mask="account-name"
          data-testid="sync-banner-account"
        >{{ otherAccountName }}</span>
        <span
          data-testid="sync-banner-progress"
          data-feedback-unmask="sync-progress"
        >{{ progressText }}</span>
        <span
          v-if="etaText !== null"
          data-testid="sync-banner-eta"
          data-feedback-unmask="sync-eta"
        >{{ etaText }}</span>
      </div>
      <div class="task-popover-actions">
        <AppAction
          class="text-action"
          type="button"
          data-testid="sync-banner-open"
          @click="openSyncHealth"
        >
          查看进度
        </AppAction>
        <AppAction
          class="text-action"
          type="button"
          aria-label="折叠同步进度横幅"
          @click="closeDetails"
        >
          收起
        </AppAction>
      </div>
    </div>
  </div>
</template>
