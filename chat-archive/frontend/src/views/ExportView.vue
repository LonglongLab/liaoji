<script setup lang="ts">
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, onUnmounted, provide, ref, watch, toRef } from "vue";

import type { ExportEstimate, ExportReport, MessageSummary, ExportSummary } from "@/api/archiveApi";
import { downloadBlob } from "@/utils/download";
import { apiErrorMessage } from "@/utils/errors";
import { useArchiveApi } from "@/api/injection";
import WorkspaceAccountNotice from "@/components/WorkspaceAccountNotice.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import AppShell from "@/components/AppShell.vue";
import ExportBuilderForm from "@/components/ExportBuilderForm.vue";
import ExportHistoryList from "@/components/ExportHistoryList.vue";
import ExportJobCard from "@/components/ExportJobCard.vue";
import ExportDeleteSheet from "@/components/ExportDeleteSheet.vue";
import { useExportViewport } from "@/composables/useExportViewport";
import "@/styles/export.css";
import { useExportConversations } from "@/composables/workspaceModules";
import { useJobFollower } from "@/composables/useJobFollower";
import { useActiveJobs } from "@/composables/activeJobs";
import { sanitizeExportTitle, useExportBuilderStore } from "@/stores/exportBuilder";
import { useWorkspaceModuleScope } from "@/composables/workspaceModules";
import { workspaceKey } from "@/lib/workspaceContext";

const api = useArchiveApi();
const queryClient = useQueryClient();
const props = withDefaults(defineProps<{ mode?: "local" | "remote" }>(), { mode: "local" });
provide(workspaceKey, props.mode);
const workspace = useWorkspaceModuleScope(toRef(props, "mode"));
const { accountId, accountName } = workspace;
const store = useExportBuilderStore();
const follower = useJobFollower(api);
const viewport = useExportViewport();
const pageTab = ref<"new" | "history">("new");
const searchFocused = ref(false);
const dismissJob = (): void => {
  follower.stop();
  follower.job.value = null;
  store.clearFollowing();
};
const openNewExport = (): void => {
  pageTab.value = "new";
  searchFocused.value = false;
  deletionNotice.value = null;
  const status = follower.job.value?.status;
  if (status === "completed") {
    store.customTitle = null;
    store.dateOverrides = {};
    store.setPeriod("month");
  }
  store.step = 1;
  if (status === "completed" || status === "failed" || status === "interrupted" || status === "cancelled") {
    dismissJob();
  }
};



const searchText = ref("");
const conversationsQuery = useExportConversations(workspace, searchText);
const conversations = conversationsQuery.conversations;

const historyQuery = useQuery({
  queryKey: computed(() => ["exports", workspace.identity.value, accountId.value] as const),
  enabled: computed(() => accountId.value !== null),
  queryFn: (): Promise<ExportSummary[]> => {
    const account = accountId.value;
    if (account === null) return Promise.resolve([]);
    return api.listExports(account);
  },
});
const historyErrorText = computed(() => {
  const error = historyQuery.error.value;
  if (error === null) return null;
  return apiErrorMessage(error, "暂时无法加载导出历史。");
});

// 「开始导出」从前只在 POST 在途的那一瞬间灰着（PSU-2.106）。作业一建出来按钮就
// 亮回来，手滑点两下＝两份内容相同的导出各写一个文件，各占一遍磁盘和时间。
//
// 后端不挡这一条：两份导出写的是两个文件，多导几份本来就允许。要挡的只是「没看见
// 已经有一个在跑」，所以闸门放在界面上。
const activeJobs = useActiveJobs(api, accountId, workspace.identity);
const runningExport = activeJobs.runningExport;

const estimate = ref<ExportEstimate | null>(null);
const estimating = ref(false);
const creating = ref(false);
const actionError = ref<string | null>(null);
const preview = ref<MessageSummary[]>([]);
const previewError = ref<string | null>(null);
const previewLoading = ref(false);
const previewCursor = ref<string | null>(null);
const previewConversationId = ref<string | null>(null);
let previewRequest = 0;
const resultBusy = ref(false);
const deleting = ref(false);
const deleteTarget = ref<ExportSummary | null>(null);
const deleteError = ref<string | null>(null);
const deletionNotice = ref<string | null>(null);
let deleteSequence = 0;
const downloadUrls = new Map<string, Set<() => void>>();
const revokeDownloads = (id?: string): void => {
  for (const [key, revokers] of downloadUrls) {
    if (id !== undefined && key !== id) continue;
    for (const revoke of revokers) revoke();
    downloadUrls.delete(key);
  }
};
const closeDelete = (): void => { if (!deleting.value) {deleteTarget.value=null;deleteError.value=null;} };
const requestDelete = (id: string): void => {
  if (deleting.value || resultBusy.value) return;
  const item = historyQuery.data.value?.find(record => record.id === id);
  if (item === undefined || item.status === "running") return;
  deletionNotice.value = null;
  deleteError.value = null;
  deleteTarget.value = item;
};
// Backward-compatible inline report hydration when talking to an older backend
// whose GET /api/v1/exports items do not yet include the `report` field.
const fallbackReports = ref<Record<string, ExportReport>>({});
const fallbackReportLoading = ref<Record<string, boolean>>({});
const fallbackReportErrors = ref<Record<string, string>>({});
let reportSession = 0;
const clearFallbackReports = (): void => {
  reportSession += 1;
  fallbackReports.value = {};
  fallbackReportLoading.value = {};
  fallbackReportErrors.value = {};
};
const dropFallbackReport = (id: string): void => {
  const { [id]: _r, ...nextReports } = fallbackReports.value;
  const { [id]: _l, ...nextLoading } = fallbackReportLoading.value;
  const { [id]: _e, ...nextErrors } = fallbackReportErrors.value;
  void _r; void _l; void _e;
  fallbackReports.value = nextReports;
  fallbackReportLoading.value = nextLoading;
  fallbackReportErrors.value = nextErrors;
};
const scopeKey = computed(() => JSON.stringify([workspace.identity.value, accountId.value, store.conversationIds, store.allConversations,
  store.period === "all" ? null : [store.dateFromInput, store.dateToInput],
  store.activeOverrides, store.includeImages, store.includeAudio, store.includeFiles, store.includeVideo]));
const resetPreview = (): void => {
  previewRequest += 1;
  preview.value = [];
  previewError.value = null;
  previewLoading.value = false;
  previewCursor.value = null;
  previewConversationId.value = null;
};
watch(scopeKey, () => { estimate.value = null; resetPreview(); });


const messageOf = (error: unknown): string =>
  apiErrorMessage(error, "服务暂时没有响应。");

const confirmDelete = async (): Promise<void> => {
  const target=deleteTarget.value;
  const account=accountId.value;
  const identity=workspace.identity.value;
  if (target===null || account===null || deleting.value) return;
  const sequence=++deleteSequence;
  const isCurrent=():boolean=>sequence===deleteSequence && account===accountId.value && identity===workspace.identity.value;
  deleting.value=true;
  deleteError.value=null;
  revokeDownloads(target.id);
  try {
    const result=await api.deleteExport(target.id,account);
    const historyKey=["exports",identity,account];
    await queryClient.cancelQueries({queryKey:historyKey,exact:true});
    queryClient.setQueryData<ExportSummary[]>(historyKey,items=>items?.filter(item=>item.id!==target.id));
    const jobsKey=identity.startsWith("local:") ? ["jobs",account] : ["jobs",identity,account];
    await queryClient.resetQueries({queryKey:jobsKey,exact:true});
    if (!isCurrent()) return;
    if(store.followingExportId===target.id){
      follower.stop();follower.job.value=null;store.clearFollowing();
      resetPreview();estimate.value=null;
    }
    dropFallbackReport(target.id);
    deleteTarget.value=null;
    deletionNotice.value=result.legacy_job_history_retained
      ? "导出产物与记录已清理。旧任务没有导出关联，已保留以避免误删。"
      : "导出产物与记录已清理，原始聊天和附件保留。";
    await Promise.all([historyQuery.refetch(),activeJobs.refetch()]);
  } catch(error:unknown) {
    if(isCurrent()) {deleteError.value=messageOf(error);void historyQuery.refetch();}
  } finally {if(isCurrent())deleting.value=false;}
};

const loadPreview = async (conversationId: string | null, append = false): Promise<void> => {
  const account = accountId.value;
  const current = estimate.value;
  if (account === null || current === null) return;
  const cursor = append ? previewCursor.value : null;
  if (append && (previewLoading.value || cursor === null || conversationId !== previewConversationId.value)) return;
  const request = ++previewRequest;
  const key = scopeKey.value;
  previewConversationId.value = conversationId;
  if (!append) {
    preview.value = [];
    previewCursor.value = null;
  }
  previewError.value = null;
  previewLoading.value = false;
  if (current.message_count === 0 || (conversationId !== null && current.conversations !== undefined
    && !current.conversations.some(chat => chat.conversation_id === conversationId))) return;
  const scope = store.scopeFor(account);
  // The preview endpoint is bounded; request just the selected conversation
  // using exactly the dates that will be applied to that conversation in the ZIP.
  if (conversationId !== null) {
    const override = scope.conversation_date_ranges?.find(range => range.conversation_id === conversationId);
    scope.conversation_ids = [conversationId];
    if (override !== undefined) {
      scope.date_from = override.date_from ?? null;
      scope.date_to = override.date_to ?? null;
    }
    delete scope.conversation_date_ranges;
  }
  const isCurrent = (): boolean => request === previewRequest && key === scopeKey.value;
  previewLoading.value = true;
  try {
    const result = await api.previewExport(scope, { limit: 30, ...(cursor === null ? {} : { cursor }) });
    if (isCurrent()) {
      const items = workspace.normalizePreview(result.items);
      preview.value = append ? [...preview.value, ...items] : items;
      previewCursor.value = result.next_cursor ?? null;
    }
  } catch (error: unknown) {
    if (isCurrent()) previewError.value = messageOf(error);
  } finally {
    if (isCurrent()) previewLoading.value = false;
  }
};

const runEstimate = async (): Promise<void> => {
  const account = accountId.value;
  if (account === null || estimating.value) return;
  estimating.value = true;
  actionError.value = null;
  const key = scopeKey.value;
  try {
    const scope = store.scopeFor(account);
    const result = await api.estimateExport(scope);
    if (key !== scopeKey.value || store.step !== 2) return;
    if (result.conversations !== undefined) {
      for (const chat of result.conversations) {
        if (chat.display_name) store.conversationNames[chat.conversation_id] = chat.display_name;
      }
    }
    estimate.value = result;
    store.step = 3;
    void loadPreview(result.conversations?.[0]?.conversation_id ?? (store.allConversations ? null : store.conversationIds[0] ?? null));
  } catch (error: unknown) {
    if (key === scopeKey.value) actionError.value = messageOf(error);
  } finally {
    estimating.value = false;
  }
};

const startExport = async (): Promise<void> => {
  const account = accountId.value;
  const identity = workspace.identity.value;
  if (account === null || creating.value || runningExport.value !== null || !store.hasScope || !store.validDates || estimate.value === null || estimate.value.message_count === 0) return;
  creating.value = true;
  actionError.value = null;
  deletionNotice.value = null;
  try {
    const created = await api.createExport(store.scopeFor(account), "html");
    if (identity !== workspace.identity.value) return;
    store.startFollowing(created.job_id, created.export_id);
    // 立刻把作业列表要回来（PSU-2.108）。`useActiveJobs` 只在**缓存里已经有**
    // 活跃作业时才轮询，而刚建出来的这一个还不在缓存里；下面那次 refetch 要等
    // 作业**跑完**才发生。不补这一下，`creating` 一落按钮就亮回来，
    // 「手滑点两下」照旧写出两份内容相同的导出——这条闸门要防的正是它。
    void activeJobs.refetch();

  } catch (error: unknown) {
    actionError.value = messageOf(error);
  } finally {
    creating.value = false;
  }
};

watch(workspace.identity, (identity) => {
  deleteSequence+=1;
  deleteTarget.value=null;deleteError.value=null;deleting.value=false;deletionNotice.value=null;
  revokeDownloads();
  follower.stop();
  follower.job.value = null;
  store.bindWorkspace(identity);
  clearFallbackReports();
  pageTab.value = "new";
  searchFocused.value = false;
  searchText.value = "";
  estimate.value = null;
  actionError.value = null;
}, { immediate: true });

onUnmounted(() => {
  deleteSequence+=1;
  revokeDownloads();
  follower.stop();
  clearFallbackReports();
});

const hydrateReport = async (id: string): Promise<void> => {
  const account = accountId.value;
  const identity = workspace.identity.value;
  if (account === null || typeof api.getExportReport !== "function") return;
  const session = reportSession;
  fallbackReportLoading.value = { ...fallbackReportLoading.value, [id]: true };
  if (id in fallbackReportErrors.value) {
    const { [id]: _old, ...rest } = fallbackReportErrors.value;
    void _old;
    fallbackReportErrors.value = rest;
  }
  const isCurrent = (): boolean =>
    session === reportSession && account === accountId.value && identity === workspace.identity.value;
  try {
    const report = await api.getExportReport(id, account);
    if (isCurrent()) {
      fallbackReports.value = { ...fallbackReports.value, [id]: report };
    }
  } catch (error: unknown) {
    if (isCurrent()) {
      fallbackReportErrors.value = { ...fallbackReportErrors.value, [id]: messageOf(error) };
    }
  } finally {
    if (isCurrent()) {
      const { [id]: _done, ...rest } = fallbackReportLoading.value;
      void _done;
      fallbackReportLoading.value = rest;
    }
  }
};
watch([pageTab, () => historyQuery.data.value, workspace.identity, accountId], ([tab, items, _identity, account]) => {
  void _identity;
  if (tab !== "history" || account === null || items === undefined || typeof api.getExportReport !== "function") return;
  for (const item of items) {
    if (
      item.status === "ready"
      && item.format === "html"
      && item.bundle_available === true
      && !item.deletion_pending
      && item.report === undefined
      && !(item.id in fallbackReports.value)
      && !fallbackReportLoading.value[item.id]
      && !(item.id in fallbackReportErrors.value)
    ) {
      void hydrateReport(item.id);
    }
  }
}, { immediate: true });
const downloadResult = async (id: string): Promise<void> => {
  const account = accountId.value;
  const identity = workspace.identity.value;
  if (account === null || resultBusy.value) return;
  resultBusy.value = true;
  actionError.value = null;
  try {
    const blob = await api.downloadExport(id, account);
    if (account !== accountId.value || identity !== workspace.identity.value) return;
    const item = historyQuery.data.value?.find(record => record.id === id);
    const title = item?.scope.title;
    const label = typeof title === "string" ? sanitizeExportTitle(title) : "聊天记录";
    const revokers = downloadUrls.get(id) ?? new Set<() => void>();
    const revoke = downloadBlob(blob, `${label || "聊天记录"}.zip`, { revokeAfterMs: 60_000 });
    revokers.add(revoke);
    downloadUrls.set(id, revokers);
    globalThis.setTimeout(() => {
      revokers.delete(revoke);
      if (revokers.size === 0) downloadUrls.delete(id);
    }, 60_000);
  } catch (error: unknown) { actionError.value = messageOf(error); }
  finally { resultBusy.value = false; }
};
const openFolder = async (id: string): Promise<void> => {
  const account = accountId.value;
  if (account === null) return;
  actionError.value = null;
  try { await api.openExportFolder(id, account); }
  catch (error: unknown) { actionError.value = messageOf(error); }
};
watch(() => follower.job.value?.status, (status) => {
  if (status === "completed" && follower.job.value?.source_account_id === accountId.value) {
    deletionNotice.value = null;
    pageTab.value = "history";
    searchFocused.value = false;
  }
});
const resumableExport = computed(() => runningExport.value ?? activeJobs.jobs.value.find(job => job.kind === "export" && job.status === "paused") ?? null);
watch(resumableExport, (job) => {
  if (job !== null && job.source_account_id === accountId.value && store.followingJobId === null) store.followingJobId = job.id;
}, { immediate: true });
watch([accountId, () => store.followingJobId], ([account, id]) => {
  if (account === null || id === null) return;
  void follower.follow(id, account).then(() => Promise.all([historyQuery.refetch(), activeJobs.refetch()]));
}, { immediate: true });

const pauseJob = async (): Promise<void> => {
  if (accountId.value !== null) await follower.pause(accountId.value);
};
const resumeJob = async (): Promise<void> => {
  const account = accountId.value;
  const jobId = store.followingJobId;
  if (account === null || jobId === null) return;
  await follower.resume(account);
  void follower.follow(jobId, account).then(() => historyQuery.refetch());
};
const cancelJob = async (): Promise<void> => {
  if (accountId.value !== null) await follower.cancel(accountId.value);
};
const jobFocused = computed(() => {
  const job = follower.job.value;
  return pageTab.value === "new" && job?.source_account_id === accountId.value
    && ["queued", "running", "pausing", "paused"].includes(job.status);
});
</script>

<template>
  <AppShell
    class="export-shell"
    :class="{ 'is-export-searching': searchFocused }"
    :style="viewport.style.value"
    variant="app"
    :account-name="accountName"
    :mode="mode"
  >
    <section
      class="export-page"
    >
      <header class="export-page-heading">
        <h1 class="page-title">
          保存聊天记录
        </h1>
      </header>
      <nav
        class="export-page-tabs"
        aria-label="导出页面"
      >
        <button
          type="button"
          :aria-pressed="pageTab === 'new'"
          @click="openNewExport"
        >
          新建导出
        </button>
        <button
          type="button"
          aria-label="查看导出记录"
          :aria-pressed="pageTab === 'history'"
          @click="pageTab = 'history'"
        >
          导出记录 <small>{{ historyQuery.data.value?.length ?? 0 }}</small>
        </button>
      </nav>
      <WorkspaceAccountNotice
        v-if="accountId === null"
        :hint="workspace.accountHint.value"
        :guide="workspace.accountGuide.value"
        :can-retry="workspace.canRetry.value"
        @retry="workspace.retryAccounts"
      />
      <div
        class="export-workspace"
        :class="{ 'is-job-focused': jobFocused }"
      >
        <div class="export-live-job">
          <ExportJobCard
            :job="follower.job.value?.source_account_id === accountId ? follower.job.value : null"
            :export-id="store.followingExportId"
            @pause="pauseJob"
            @resume="resumeJob"
            @cancel="cancelJob"
            @dismiss="dismissJob"
          />
        </div>
        <div
          v-if="pageTab === 'new'"
          v-show="!jobFocused"
          class="export-builder-area"
        >
          <ExportBuilderForm
            :key="workspace.identity.value"
            :conversations="conversations"
            :account-id="accountId"
            :attachment-loader="workspace.loadAttachment"
            :thumbnail-loader="workspace.loadThumbnail"
            :preview="preview"
            :preview-error="previewError"
            :preview-loading="previewLoading"
            :preview-has-more="previewCursor !== null"
            :preview-conversation-id="previewConversationId"
            :search-text="searchText"
            :avatar-for="conversationsQuery.avatarFor"
            :conversation-loading="conversationsQuery.isLoading.value"
            :conversation-refreshing="conversationsQuery.isPlaceholderData.value"
            :has-more="conversationsQuery.hasNextPage.value"
            :loading-more="conversationsQuery.isFetchingNextPage.value"
            :conversation-error="conversationsQuery.error.value === null ? null : '暂时无法加载聊天列表'"
            :estimate="estimate"
            :estimating="estimating"
            :creating="creating"
            :running="runningExport !== null"
            :error-text="actionError"
            @search="searchText = $event"
            @more="conversationsQuery.fetchNextPage()"
            @retry-conversations="conversationsQuery.refetch()"
            @estimate="runEstimate"
            @preview-conversation="loadPreview"
            @preview-more="loadPreview(previewConversationId, true)"
            @start="startExport"
            @search-focus="searchFocused = $event"
            @visible-change="conversationsQuery.setVisibleIds($event)"
          />
        </div>
        <div
          v-else
          class="export-history-area"
        >
          <AppNotice
            v-if="deletionNotice !== null"
            tone="neutral"
            layout="bar"
            dismissible
            dismiss-label="关闭清理提示"
            class="export-deletion-notice"
            @dismiss="deletionNotice = null"
          >
            {{ deletionNotice }}
          </AppNotice>
          <AppNotice
            v-if="actionError !== null"
            tone="danger"
            layout="inline"
            class="export-action-error"
          >
            {{ actionError }}
          </AppNotice>
          <ExportHistoryList
            :items="historyQuery.data.value ?? []"
            :allow-folder="workspace.canOpenFolder.value"
            :busy="resultBusy || deleting"
            :loading="historyQuery.isLoading.value"
            :error-text="historyErrorText"
            :fallback-reports="fallbackReports"
            :fallback-report-loading="fallbackReportLoading"
            :fallback-report-errors="fallbackReportErrors"
            @download="downloadResult"
            @folder="openFolder"
            @retry-report="hydrateReport"
            @retry="historyQuery.refetch()"
            @delete="requestDelete"
          />
        </div>
      </div>
    </section>
    <ExportDeleteSheet
      :open="deleteTarget !== null"
      :title="typeof deleteTarget?.scope.title === 'string' ? deleteTarget.scope.title : '聊天记录'"
      :busy="deleting"
      :error-text="deleteError"
      @close="closeDelete"
      @confirm="confirmDelete"
    />
  </AppShell>
</template>
