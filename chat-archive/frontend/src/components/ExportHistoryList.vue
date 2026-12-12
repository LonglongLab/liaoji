<script setup lang="ts">
import { TriangleAlert } from "@lucide/vue";
import { computed } from "vue";
import AppAction from "@/components/ui/AppAction.vue";
import SettingsTip from "@/components/SettingsTip.vue";
import type { ExportReport, ExportSummary } from "@/api/archiveApi";
import { formatByteSize } from "@/utils/format";
import { formatRelativeTime } from "@/utils/time";

const props = defineProps<{
  items: ExportSummary[];
  busy?: boolean;
  allowFolder?: boolean;
  loading: boolean;
  errorText: string | null;
  fallbackReports?: Record<string, ExportReport>;
  fallbackReportLoading?: Record<string, boolean>;
  fallbackReportErrors?: Record<string, string>;
}>();

const emit = defineEmits<{
  retry: [];
  download: [id: string];
  folder: [id: string];
  retryReport: [id: string];
  delete: [id: string];
}>();

const statusLabels: Record<ExportSummary["status"], string> = {
  running: "进行中",
  ready: "已完成",
  failed: "失败",
  cancelled: "已取消",
  missing: "文件缺失",
};

// 四档，不是三档：异常（失败 / 文件缺失）要能和「进行中」一眼分开，
// 而「已取消」是人自己停的，报红是冤枉它。（PA-UI-010）
const statusTone = (status: ExportSummary["status"]): string => {
  if (status === "ready") return "is-safe";
  if (status === "running") return "is-warning";
  if (status === "cancelled") return "is-neutral";
  return "is-danger";
};

const formatLabels: Record<ExportSummary["format"], string> = {
  jsonl: "JSONL",
  json: "JSON",
  csv: "CSV",
  html: "聊天网页包",
};

const sizeOf = (bytes: number | null): string =>
  formatByteSize(bytes, { minUnit: "KB", maxUnit: "MB" }) ?? "—";

const verdictText = (report: ExportReport): string => {
  if (report.missing > 0) {
    return `有 ${report.missing.toLocaleString("zh-CN")} 个附件没能带上，相关消息仍已保留。`;
  }
  if (report.included === 0 && report.excluded === 0) {
    return "本次范围无附件，消息正文已全部保存。";
  }
  return "已选择的可用附件均已带上。";
};

const isExportReport = (value: unknown): value is ExportReport =>
  typeof value === "object"
  && value !== null
  && typeof (value as Partial<ExportReport>).included === "number"
  && typeof (value as Partial<ExportReport>).missing === "number"
  && typeof (value as Partial<ExportReport>).excluded === "number";

const entries = computed(() =>
  props.items.map((item) => {
    const eligible =
      item.status === "ready"
      && item.format === "html"
      && item.bundle_available === true
      && !item.deletion_pending;
    const rawReport = item.report ?? props.fallbackReports?.[item.id] ?? null;
    const inlineReport = isExportReport(rawReport) ? rawReport : null;
    const reportLoading = eligible && inlineReport === null && Boolean(props.fallbackReportLoading?.[item.id]);
    const reportError = eligible && inlineReport === null ? (props.fallbackReportErrors?.[item.id] ?? null) : null;
    return {
      item,
      report: eligible ? inlineReport : null,
      reportLoading,
      reportError,
      showReport: eligible && (inlineReport !== null || reportLoading || reportError !== null),
    };
  }),
);
</script>

<template>
  <div
    class="export-history"
    aria-label="导出历史"
  >
    <span class="section-label">导出历史</span>
    <div
      v-if="errorText !== null"
      class="notice-warn"
      role="alert"
    >
      <strong>历史加载失败</strong>
      <p>{{ errorText }}</p>
      <AppAction
        class="text-action"
        type="button"
        @click="emit('retry')"
      >
        重新加载
      </AppAction>
    </div>
    <p
      v-else-if="loading"
      class="export-note"
    >
      正在加载历史……
    </p>
    <p
      v-else-if="items.length === 0"
      class="export-note"
    >
      还没有导出记录。
    </p>
    <div
      v-else
      class="list-stack"
    >
      <article
        v-for="entry in entries"
        :key="entry.item.id"
        class="export-history-row"
      >
        <div class="job-row-head">
          <strong data-feedback-mask="conversation-name">{{ typeof entry.item.scope.title === "string" ? entry.item.scope.title : formatLabels[entry.item.format] }}</strong>
          <span
            class="job-status status-badge"
            :class="entry.item.deletion_pending ? 'is-warning' : statusTone(entry.item.status)"
          >{{ entry.item.deletion_pending ? '待清理' : statusLabels[entry.item.status] }}</span>
        </div>
        <div class="export-history-meta-row">
          <small class="export-history-meta">
            {{ entry.item.record_count?.toLocaleString("zh-CN") ?? "—" }} 条 · {{ sizeOf(entry.item.size_bytes) }} ·
            {{ formatRelativeTime(entry.item.created_at) }}
            <template v-if="entry.item.status === 'missing'">
              · 文件已被移动或删除
            </template>
            <template v-else-if="entry.item.error_code !== null">
              · {{ entry.item.error_code }}
            </template>
          </small>
          <span
            v-if="entry.showReport"
            class="export-history-report"
            aria-label="导出报告汇总"
          >
            <template v-if="entry.report !== null">
              <span class="export-history-metric">
                附件已带上 <em :class="{ 'is-zero': entry.report.included === 0 }">{{ entry.report.included.toLocaleString("zh-CN") }}</em>
              </span>
              <span
                class="export-history-sep"
                aria-hidden="true"
              >·</span>
              <span
                class="export-history-metric"
                :class="{ 'is-missing': entry.report.missing > 0 }"
              >
                <TriangleAlert
                  v-if="entry.report.missing > 0"
                  :size="13"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                没能带上 <em :class="{ 'is-zero': entry.report.missing === 0 }">{{ entry.report.missing.toLocaleString("zh-CN") }}</em>
              </span>
              <span
                class="export-history-sep"
                aria-hidden="true"
              >·</span>
              <span class="export-history-metric">
                没有选择 <em :class="{ 'is-zero': entry.report.excluded === 0 }">{{ entry.report.excluded.toLocaleString("zh-CN") }}</em>
              </span>
              <SettingsTip label="查看附件统计说明">
                <span class="export-tip-verdict">{{ verdictText(entry.report) }}</span>
                <span class="export-tip-detail">没能带上：已选择保存，但未能取得附件。没有选择：你没有勾选这一类附件，不算缺失。</span>
              </SettingsTip>
            </template>
            <span
              v-else-if="entry.reportLoading"
              role="status"
              class="export-history-report-state"
            >
              正在读取这份记录的报告…
            </span>
            <span
              v-else-if="entry.reportError !== null"
              role="alert"
              class="export-history-report-state is-error"
            >
              报告暂时无法加载
              <AppAction
                type="button"
                variant="inline"
                class="export-history-report-retry"
                aria-label="重新加载导出报告"
                @click="emit('retryReport', entry.item.id)"
              >
                重新加载
              </AppAction>
            </span>
          </span>
        </div>

        <div class="button-row">
          <AppAction
            v-if="allowFolder !== false && entry.item.status === 'ready' && entry.item.format === 'html' && !entry.item.deletion_pending"
            class="button secondary"
            variant="secondary"
            type="button"
            :disabled="busy"
            @click="emit('folder', entry.item.id)"
          >
            打开保存目录
          </AppAction>
          <AppAction
            v-if="entry.item.status === 'ready' && entry.item.format === 'html' && entry.item.bundle_available && !entry.item.deletion_pending"
            class="button secondary"
            variant="secondary"
            type="button"
            :disabled="busy"
            @click="emit('download', entry.item.id)"
          >
            下载网页包
          </AppAction>
          <AppAction
            class="button secondary export-delete-action"
            variant="secondary"
            type="button"
            :disabled="busy || entry.item.status === 'running'"
            :title="entry.item.status === 'running' ? '先取消任务，等待结束后再删除' : undefined"
            @click="emit('delete', entry.item.id)"
          >
            {{ entry.item.deletion_pending ? '重试删除' : '删除' }}
          </AppAction>
        </div>
        <p
          v-if="entry.item.status === 'running'"
          class="export-note"
        >
          先取消任务，等待结束后再删除。
        </p>
      </article>
    </div>
  </div>
</template>

<style scoped>
.export-delete-action { color: var(--danger); }
</style>
