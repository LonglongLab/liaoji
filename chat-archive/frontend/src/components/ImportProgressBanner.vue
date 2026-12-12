<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import DiagnosticReportLink from "@/components/ui/DiagnosticReportLink.vue";
import { ChevronDown } from "@lucide/vue";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import type { Job } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import { useOnboardingStore } from "@/stores/onboarding";
import { formatBytes } from "@/utils/format";
import {
  formatEta,
  type JobProgress,
  jobProgressOf,
  stageProgressOf,
} from "@/utils/progressEta";
import { formatDateLabel } from "@/utils/time";

const api = useArchiveApi();
const store = useOnboardingStore();
const router = useRouter();

// 顶栏胶囊默认收起详情浮层，避免后台自动更新打断浏览或推动整页布局（PSU-2.302）。
const detailsOpen = ref(false);
const host = ref<HTMLElement | null>(null);
// 完成态只在"本会话内看着它完成"时提示一次;应用启动时读到的历史完成
// 任务不弹——那不是新信息。
const completedJobId = ref<string | null>(null);
const dismissedJobId = ref<string | null>(null);

const job = computed(() => store.currentJob);
const activeJob = computed(() => store.activeImportJob);
const failedJob = computed<Job | null>(() => {
  const current = job.value;
  return current !== null && current.kind === "import" && current.status === "failed"
    ? current
    : null;
});
const pausedJob = computed<Job | null>(() => {
  const current = job.value;
  return current !== null && current.kind === "import" && current.status === "paused"
    ? current
    : null;
});

watch(
  activeJob,
  (current) => {
    if (current !== null) store.ensureFollowing(api);
  },
  { immediate: true },
);

watch(
  () => [job.value?.id ?? null, job.value?.status ?? null] as const,
  ([id, status], [previousId, previousStatus]) => {
    if (
      id !== null &&
      status === "completed" &&
      previousId === id &&
      previousStatus !== null &&
      previousStatus !== "completed"
    ) {
      completedJobId.value = id;
    }
    if (id === null || (id !== previousId && status !== "failed" && status !== "paused")) {
      detailsOpen.value = false;
    }
  },
);

const showCompleted = computed(
  () =>
    job.value !== null &&
    job.value.id === completedJobId.value &&
    job.value.id !== dismissedJobId.value,
);

const progress = computed<JobProgress | null>(() =>
  activeJob.value === null ? null : jobProgressOf(activeJob.value),
);

const percent = computed<number | null>(() => progress.value?.percent ?? null);

const etaText = computed<string | null>(() => {
  const current = activeJob.value;
  if (current === null) return null;
  const here = stageProgressOf(current);
  return here === null || here.etaSeconds === null
    ? null
    : `预计还需 ${formatEta(here.etaSeconds)}`;
});

const coverageText = computed(() => {
  const current = activeJob.value;
  if (current === null) return null;
  if (current.oldest_imported_at === null) return null;
  return `已导入至 ${formatDateLabel(current.oldest_imported_at)}`;
});

const progressText = computed(() => {
  const current = activeJob.value;
  if (current === null) return "";
  const format = new Intl.NumberFormat("zh-CN");
  const here = progress.value;
  if (here === null) return `${format.format(current.progress_current)} 条`;
  if (here.unit === "bytes") return `${formatBytes(here.done)} / ${formatBytes(here.total)}`;
  return `${format.format(here.done)} / ${format.format(here.total)} 条`;
});

const AUTO_PREFIX = "自动 · ";
const autoPrefix = (current: Job | null): string =>
  current?.trigger === "auto" ? AUTO_PREFIX : "";

const stageText = computed(() => {
  const current = activeJob.value;
  if (current === null) return "";
  const prefix = autoPrefix(current);
  if (current.stage === "decrypting") return `${prefix}正在读取与解密`;
  if (current.trigger === "auto") return `${prefix}正在更新本机档案`;
  return `${prefix}历史消息仍在导入`;
});

const pillLabel = computed(() => {
  const current = activeJob.value;
  if (current === null) return "";
  const base = current.trigger === "auto" ? "自动更新" : "导入中";
  return percent.value !== null ? `${base} ${String(percent.value)}%` : `${base}…`;
});

const completedText = computed(() =>
  job.value?.trigger === "auto" ? "本机档案已更新" : "历史消息导入完成",
);

const toggleDetails = (): void => {
  detailsOpen.value = !detailsOpen.value;
};

const closeDetails = (): void => {
  detailsOpen.value = false;
};

const reopenProgress = (): void => {
  detailsOpen.value = false;
  if (store.reopenImportProgress()) void router.push("/start");
};

const dismissCompleted = (): void => {
  dismissedJobId.value = completedJobId.value;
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
</script>

<template>
  <div
    v-if="activeJob !== null"
    ref="host"
    class="task-pill-wrap"
  >
    <button
      class="task-pill-trigger is-active"
      type="button"
      aria-haspopup="dialog"
      :aria-expanded="detailsOpen ? 'true' : 'false'"
      :aria-label="detailsOpen ? '收起导入进度详情' : '展开导入进度详情'"
      data-testid="import-banner-collapsed"
      data-feedback-unmask="import-collapsed"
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
      data-testid="import-banner"
    >
      <div class="task-popover-head">
        <strong data-feedback-unmask="import-stage">{{ stageText }}</strong>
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
        <span
          v-if="coverageText"
          data-testid="import-banner-coverage"
          data-feedback-unmask="import-coverage"
        >{{ coverageText }}</span>
        <span
          data-testid="import-banner-progress"
          data-feedback-unmask="import-progress"
        >{{ progressText }}<template v-if="percent !== null">（{{ percent }}%）</template></span>
        <span
          v-if="etaText !== null"
          data-testid="import-banner-eta"
          data-feedback-unmask="import-eta"
        >{{ etaText }}</span>
      </div>
      <div class="task-popover-actions">
        <AppAction
          class="text-action"
          type="button"
          @click="reopenProgress"
        >
          查看详情
        </AppAction>
        <AppAction
          class="text-action"
          type="button"
          aria-label="折叠导入进度横幅"
          @click="closeDetails"
        >
          收起
        </AppAction>
      </div>
    </div>
  </div>

  <div
    v-else-if="pausedJob !== null"
    ref="host"
    class="task-pill-wrap"
  >
    <button
      class="task-pill-trigger is-paused"
      type="button"
      aria-haspopup="dialog"
      :aria-expanded="detailsOpen ? 'true' : 'false'"
      data-testid="import-banner-paused-trigger"
      @click="toggleDetails"
    >
      <span class="task-pill-label">{{ autoPrefix(pausedJob) }}导入已暂停</span>
      <ChevronDown
        class="task-pill-chevron"
        :class="{ 'is-open': detailsOpen }"
        :size="14"
        :stroke-width="2"
        aria-hidden="true"
      />
    </button>
    <div
      v-if="detailsOpen"
      class="task-pill-popover is-paused"
      role="status"
      data-testid="import-banner-paused"
    >
      <div class="task-popover-head">
        <strong>{{ autoPrefix(pausedJob) }}导入已暂停</strong>
      </div>
      <p class="task-popover-note">
        历史消息尚未导完，已归档内容可正常浏览。
      </p>
      <div class="task-popover-actions">
        <AppAction
          class="text-action"
          type="button"
          @click="reopenProgress"
        >
          前往处理
        </AppAction>
        <AppAction
          class="text-action"
          type="button"
          @click="closeDetails"
        >
          收起
        </AppAction>
      </div>
    </div>
  </div>

  <div
    v-else-if="failedJob !== null"
    ref="host"
    class="task-pill-wrap"
  >
    <button
      class="task-pill-trigger is-failed"
      type="button"
      aria-haspopup="dialog"
      :aria-expanded="detailsOpen ? 'true' : 'false'"
      data-testid="import-banner-failed-trigger"
      @click="toggleDetails"
    >
      <span class="task-pill-label">{{ autoPrefix(failedJob) }}导入未完成</span>
      <ChevronDown
        class="task-pill-chevron"
        :class="{ 'is-open': detailsOpen }"
        :size="14"
        :stroke-width="2"
        aria-hidden="true"
      />
    </button>
    <div
      v-if="detailsOpen"
      class="task-pill-popover is-failed"
      role="alert"
      data-testid="import-banner-failed"
    >
      <div class="task-popover-head">
        <strong data-feedback-unmask="error-code">{{ autoPrefix(failedJob) }}导入未完成（{{ failedJob.error_code ?? "未知错误" }}）</strong>
      </div>
      <p class="task-popover-note">
        已归档内容保留，可重新设置归档继续。 <DiagnosticReportLink @opened="closeDetails" />
      </p>
      <div class="task-popover-actions">
        <AppAction
          class="text-action"
          type="button"
          @click="reopenProgress"
        >
          前往处理
        </AppAction>
        <AppAction
          class="text-action"
          type="button"
          @click="closeDetails"
        >
          收起
        </AppAction>
      </div>
    </div>
  </div>

  <div
    v-else-if="showCompleted"
    class="task-pill-static is-completed"
    role="status"
    data-testid="import-banner-completed"
  >
    <span class="task-pill-label">{{ completedText }}</span>
    <AppAction
      class="text-action task-pill-dismiss"
      type="button"
      @click="dismissCompleted"
    >
      知道了
    </AppAction>
  </div>
</template>
