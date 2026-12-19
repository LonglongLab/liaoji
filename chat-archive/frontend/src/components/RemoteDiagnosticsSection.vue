<script setup lang="ts">
import { useQuery } from "@tanstack/vue-query";
import { piniaSymbol } from "pinia";
import { computed, inject, onBeforeUnmount, ref } from "vue";

import type { DiagnosticsSummary } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { capabilityState } from "@/lib/capabilities";
import { useCapabilityStore } from "@/stores/capabilities";
import { copyText } from "@/utils/clipboard";

const api = useArchiveApi();
const pinia = inject(piniaSymbol, null);
const capabilities = pinia !== null ? useCapabilityStore(pinia) : null;
const hasDiagnosticsApi = computed(() => typeof api.getDiagnosticsSummary === "function");
const canLoadDiagnostics = computed(() => {
  if (!hasDiagnosticsApi.value) return false;
  if (capabilities === null) return true;
  return (
    (capabilities.authState === null || capabilities.authState === "authenticated") &&
    capabilityState(capabilities.deployment, capabilities.states, "browser-session") !== "unsupported"
  );
});

const diagnosticsQuery = useQuery({
  queryKey: ["remote-diagnostics-summary"] as const,
  queryFn: (): Promise<DiagnosticsSummary> => {
    if (typeof api.getDiagnosticsSummary !== "function") {
      return Promise.reject(new Error("当前客户端版本不支持读取服务端诊断摘要。"));
    }
    return api.getDiagnosticsSummary();
  },
  enabled: canLoadDiagnostics,
  retry: false,
  staleTime: 15_000,
});

const summary = computed(() => diagnosticsQuery.data.value ?? null);
const loading = computed(() => diagnosticsQuery.isLoading.value && summary.value === null);
const refreshing = computed(() => diagnosticsQuery.isFetching.value && summary.value !== null);
const hasLoadError = computed(() => summary.value === null && diagnosticsQuery.error.value !== null);
const hasRefreshError = computed(() => summary.value !== null && diagnosticsQuery.error.value !== null);

const lastFault = computed(() => summary.value?.last_fault ?? null);

const storageBackendCode = computed<string>(() => {
  const diagnostic = summary.value?.diagnostic;
  if (diagnostic === undefined) return "unknown";
  const fromTag = diagnostic.tags["storage.backend"];
  if (typeof fromTag === "string" && fromTag !== "") return fromTag;
  const serverCtx = diagnostic.contexts?.server;
  const fromCtx = serverCtx?.storage_backend;
  if (typeof fromCtx === "string" && fromCtx !== "") return fromCtx;
  return "unknown";
});

const storageBackendLabel = computed<string>(() => {
  if (storageBackendCode.value === "sqlite") return "自托管 SQLite";
  if (storageBackendCode.value === "postgresql") return "PostgreSQL（冻结 v1）";
  return "自托管远程服务";
});

const persistenceSubtext = computed<string>(() => {
  const serverCtx = summary.value?.diagnostic.contexts?.server;
  const mode = serverCtx?.persistence;
  if (mode === "file") return "故障摘要跨重启保留";
  if (mode === "memory") return "当前进程内存保留";
  return "";
});

const statusBadge = computed<{ label: string; toneClass: string }>(() => {
  if (hasLoadError.value) return { label: "读取失败", toneClass: "is-warning" };
  if (loading.value) return { label: "正在读取", toneClass: "is-neutral" };
  if (lastFault.value !== null) return { label: "发现异常", toneClass: "is-warning" };
  return { label: "运行正常", toneClass: "is-safe" };
});

const faultSummaryText = computed<string>(() => {
  const fault = lastFault.value;
  if (fault === null) return "暂无最近异常";
  return `${fault.domain} / ${fault.stage} / ${fault.reason_code}`;
});

const faultDetailNote = computed<string>(() => {
  const fault = lastFault.value;
  if (fault === null) return "";
  return fault.remediation_title || fault.remediation_hint || "";
});

const copyState = ref<"idle" | "copied" | "failed">("idle");
const detailsOpen = ref(false);
let copyResetTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
let unmounted = false;

const clearCopyTimer = (): void => {
  if (copyResetTimer !== null) {
    globalThis.clearTimeout(copyResetTimer);
    copyResetTimer = null;
  }
};

onBeforeUnmount(() => {
  unmounted = true;
  clearCopyTimer();
});

const copyDiagnosticSummary = async (): Promise<void> => {
  const text = summary.value?.summary_text ?? "";
  if (text === "") return;
  clearCopyTimer();
  const ok = await copyText(text);
  if (unmounted) return;
  copyState.value = ok ? "copied" : "failed";
  if (ok) {
    copyResetTimer = globalThis.setTimeout(() => {
      if (unmounted) return;
      copyState.value = "idle";
      copyResetTimer = null;
    }, 4000);
  } else {
    detailsOpen.value = true;
  }
};

const refreshSummary = (): void => {
  clearCopyTimer();
  copyState.value = "idle";
  void diagnosticsQuery.refetch();
};
</script>

<template>
  <section
    v-if="hasDiagnosticsApi"
    id="diagnostics"
    class="settings-group"
    aria-label="诊断摘要"
    data-testid="remote-diagnostics-card"
  >
    <div class="remote-diag-header">
      <h3 class="settings-group-title">
        诊断摘要
      </h3>
      <span
        class="status-badge"
        :class="statusBadge.toneClass"
        data-testid="remote-diagnostics-badge"
      >
        {{ statusBadge.label }}
      </span>
    </div>

    <p class="remote-diag-intro">
      仅含服务版本、存储类型与脱敏包内堆栈，不含聊天内容与服务器路径。远程端不会主动联网发送反馈。
    </p>

    <AppNotice
      v-if="hasLoadError"
      tone="danger"
      layout="inline"
      :reportable="false"
      data-testid="remote-diagnostics-error"
    >
      暂时无法读取服务端诊断摘要。
      <template #actions>
        <AppAction
          variant="secondary"
          type="button"
          data-testid="remote-diagnostics-retry"
          data-feedback-action="重试读取诊断摘要"
          @click="refreshSummary"
        >
          重试
        </AppAction>
      </template>
    </AppNotice>

    <div
      v-else-if="loading"
      class="settings-list"
      role="status"
      data-testid="remote-diagnostics-loading"
    >
      <div class="settings-row">
        <div class="settings-row-main">
          <div class="settings-row-sub">
            正在读取服务端诊断摘要…
          </div>
        </div>
      </div>
    </div>

    <div
      v-else-if="summary !== null"
      class="settings-list"
      data-testid="remote-diagnostics-ready"
    >
      <AppNotice
        v-if="hasRefreshError"
        tone="danger"
        layout="inline"
        :reportable="false"
        data-testid="remote-diagnostics-refresh-error"
      >
        刷新诊断摘要失败，当前仍显示上次结果。
        <template #actions>
          <AppAction
            variant="secondary"
            type="button"
            data-testid="remote-diagnostics-refresh-retry"
            data-feedback-action="重试读取诊断摘要"
            @click="refreshSummary"
          >
            重试
          </AppAction>
        </template>
      </AppNotice>
      <div
        class="settings-row"
        data-testid="remote-diagnostics-backend-row"
      >
        <div class="settings-row-main">
          <div class="settings-row-title">
            存储后端
          </div>
          <div
            v-if="persistenceSubtext !== ''"
            class="settings-row-sub"
          >
            {{ persistenceSubtext }}
          </div>
        </div>
        <div class="settings-row-trail">
          <span class="settings-muted">{{ storageBackendLabel }}</span>
        </div>
      </div>

      <div
        class="settings-row"
        :class="{ 'remote-diag-fault-row': lastFault !== null }"
        data-testid="remote-diagnostics-fault-row"
      >
        <div class="settings-row-main">
          <div class="settings-row-title">
            最近异常
          </div>
          <div
            v-if="faultDetailNote !== ''"
            class="settings-row-sub"
          >
            {{ faultDetailNote }}
          </div>
        </div>
        <div class="settings-row-trail">
          <span
            class="settings-muted"
            :class="{ 'remote-diag-mono': lastFault !== null }"
          >{{ faultSummaryText }}</span>
        </div>
      </div>

      <div class="settings-row remote-diag-actions-row">
        <div class="remote-diag-actions">
          <AppAction
            variant="secondary"
            type="button"
            data-testid="remote-diagnostics-copy"
            data-feedback-action="复制脱敏诊断摘要"
            @click="copyDiagnosticSummary"
          >
            {{ copyState === "copied" ? "已复制诊断摘要 ✓" : "复制脱敏诊断摘要" }}
          </AppAction>
          <AppAction
            variant="quiet"
            type="button"
            :disabled="refreshing"
            data-testid="remote-diagnostics-refresh"
            data-feedback-action="刷新诊断摘要"
            @click="refreshSummary"
          >
            {{ refreshing ? "正在刷新…" : "刷新" }}
          </AppAction>
        </div>
        <p
          v-if="copyState === 'failed'"
          class="remote-diag-copy-hint"
          role="status"
          data-testid="remote-diagnostics-copy-failed"
        >
          剪贴板不可用，请展开下方手动复制。
        </p>
      </div>

      <details
        class="remote-diag-details"
        :open="detailsOpen"
        data-testid="remote-diagnostics-details"
        @toggle="detailsOpen = ($event.target as HTMLDetailsElement).open"
      >
        <summary class="settings-row">
          <span class="settings-row-main settings-row-title">
            查看脱敏诊断摘要（diag.v1）
          </span>
          <span
            class="settings-row-chevron"
            aria-hidden="true"
          >›</span>
        </summary>
        <div class="settings-row-extra">
          <pre
            class="remote-diag-pre"
            data-testid="remote-diagnostics-summary-text"
          >{{ summary.summary_text }}</pre>
        </div>
      </details>
    </div>
  </section>
</template>

<style scoped>
.remote-diag-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.375rem;
}

.remote-diag-header .settings-group-title {
  margin-bottom: 0;
}

.remote-diag-intro {
  margin: 0 0 0.75rem;
  color: var(--ink-soft);
  font-size: 0.8125rem;
  line-height: 1.55;
}

.remote-diag-mono {
  display: inline-block;
  max-width: 100%;
  font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
  font-size: 0.8125rem;
  white-space: normal;
  overflow-wrap: anywhere;
}

.remote-diag-fault-row .settings-row-trail {
  min-width: 0;
  max-width: 100%;
  white-space: normal;
}

@media (max-width: 47.99rem) {
  .remote-diag-fault-row {
    flex-direction: column;
    align-items: flex-start;
    gap: 0.375rem;
  }

  .remote-diag-fault-row .settings-row-trail {
    justify-content: flex-start;
    width: 100%;
    text-align: left;
  }
}

.remote-diag-actions-row {
  flex-direction: column;
  align-items: flex-start;
  gap: 0.5rem;
}

.remote-diag-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}

.remote-diag-copy-hint {
  margin: 0;
  color: var(--ink-soft);
  font-size: 0.8125rem;
}

.remote-diag-details > summary {
  min-height: 52px;
  cursor: pointer;
  list-style: none;
}

.remote-diag-details > summary::-webkit-details-marker {
  display: none;
}

.remote-diag-details > summary:hover {
  background: var(--surface-sunken);
}

.remote-diag-details .settings-row-chevron {
  transition: transform 0.15s ease;
}

.remote-diag-details[open] .settings-row-chevron {
  transform: rotate(90deg);
}

.remote-diag-pre {
  max-height: 16rem;
  margin: 0;
  overflow: auto;
  padding: 0.75rem;
  border-radius: 0.5rem;
  background: var(--surface-sunken);
  color: var(--ink-soft);
  font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
  font-size: 0.75rem;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
