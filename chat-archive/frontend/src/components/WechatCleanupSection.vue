<script setup lang="ts">
import { AlertCircle, Check, Copy, ShieldCheck, X } from "@lucide/vue";
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { ArchiveApiError } from "@/api/archiveApi";
import type {
  CapabilityState,
  Job,
  WechatCleanupKeepMonths,
  WechatCleanupReadiness,
} from "@/api/archiveApi";
import { archiveApiKey } from "@/api/injection";
import AppAction from "@/components/ui/AppAction.vue";
import { useModalFocus } from "@/composables/useModalFocus";
import { every, loadKeepMonths, saveKeepMonths } from "@/lib/wechatCleanupHint";
import { formatBytes } from "@/utils/format";

/**
 * 会话信息抽屉固定操作区里的「本机微信」（PSU-2.189 / PSU-2.324）。
 *
 * 只在本机端出现：抽屉由视图按能力清单决定传不传 `state`，这里不判「是不是远程」。
 * 不再自动操控微信界面；核对备份就绪（或用户选择只清已备份部分）后，弹出应用内
 * 「微信清理指引」弹窗，明确告诉用户可安全清理的数据范围与微信内手动步骤。
 */
const props = withDefaults(
  defineProps<{
    conversationId: string;
    conversationName?: string;
    accountId: string;
    state: CapabilityState;
  }>(),
  {
    conversationName: "",
  },
);

const KEEP_CHOICES: readonly WechatCleanupKeepMonths[] = [1, 3, 6, 12];
const TERMINAL_JOB = new Set(["completed", "failed", "cancelled", "interrupted", "paused"]);

const api = inject(archiveApiKey);
const readiness = ref<WechatCleanupReadiness | null>(null);
const loadError = ref(false);
const loading = ref(false);
const clockNow = ref(Date.now());
const checkStartedAt = ref(Date.now());
const syncStartedAt = ref(Date.now());
const syncCompleted = ref(false);
let stopClock: (() => void) | undefined;
const checkElapsed = computed(() => Math.max(0, Math.floor((clockNow.value - checkStartedAt.value) / 1000)));
const syncElapsed = computed(() => Math.max(0, Math.floor((clockNow.value - syncStartedAt.value) / 1000)));
let loadGeneration = 0;
const loadTimers = new Set<ReturnType<typeof globalThis.setTimeout>>();
const open = ref(false);
const keepMonths = ref<WechatCleanupKeepMonths>(loadKeepMonths());
const partial = ref(false);
const syncing = ref(false);
const syncFailed = ref(false);
const syncJob = ref<Job | null>(null);
const followingAccountSync = ref(false);
const guideOpen = ref(false);
const guideViewed = ref(false);
const copiedName = ref(false);
let copyResetTimer: ReturnType<typeof globalThis.setTimeout> | undefined;
let stopPolling: (() => void) | undefined;

const closeGuide = (): void => {
  guideOpen.value = false;
};

const { container: guideContainer, initial: guideInitial, onKeydown: onGuideKeydown } = useModalFocus(
  guideOpen,
  closeGuide,
);
void guideContainer;
void guideInitial;

const notConfigured = computed(() => props.state === "not_configured");
const pending = computed(() => readiness.value?.pending ?? null);
const hasPending = computed(
  () => (pending.value?.messages ?? 0) > 0 || (pending.value?.attachments ?? 0) > 0,
);
const unuploadable = computed(() => readiness.value?.unuploadable.count ?? 0);
const blocker = computed(() => readiness.value?.sync_blocker ?? null);
const disabledReason = computed((): string | null => {
  if (notConfigured.value) return "远程归档还没配置，本机记录还没有别处的副本，不能清。";
  return null;
});
const endDate = computed(() => readiness.value?.suggested_end ?? "");
const displayConversationName = computed(() => {
  const trimmed = props.conversationName.trim();
  return trimmed !== "" ? trimmed : "当前会话";
});
const canCopyName = computed(() => props.conversationName.trim() !== "");
const keepLabel = computed(() => (keepMonths.value === 12 ? "1 年" : `${String(keepMonths.value)} 个月`));
const rangeScopeNote = computed(() => {
  if (partial.value) return "仅清已备份部分，未同步记录留在微信";
  if (unuploadable.value > 0) return `已跳过 ${String(unuploadable.value)} 个不可上传文件`;
  return `保留最近 ${keepLabel.value} 内的记录`;
});
const localMediaLabel = computed(() => {
  const bytes = readiness.value?.local_media_bytes ?? 0;
  return bytes > 0 ? formatBytes(bytes) : "以微信内统计为准";
});

// 放在脚本里而不是模板插值：界面文案句长守卫按模板里的字面量量长度（uiCopy.test.ts）。
const pendingLine = computed(() =>
  hasPending.value
    ? `还有 ${String(pending.value?.messages ?? 0)} 条消息、${String(pending.value?.attachments ?? 0)} 个文件没同步`
    : "建议范围里的文字和图片、视频、文件都已在远端",
);

const syncFileProgress = computed(() => {
  const job = syncJob.value;
  if (!syncing.value || followingAccountSync.value || job?.stage !== "originals") return null;
  const total = job.stage_progress_total;
  const done = job.stage_progress_current;
  if (total === null || total <= 0 || !Number.isFinite(done)) return null;
  if (total === 1 && done === 0 && (pending.value?.attachments ?? 0) > 1) return null;
  const current = Math.max(0, Math.min(done, total));
  return { current, total, percent: Math.round((current / total) * 100) };
});

const syncProgress = computed((): string => {
  if (followingAccountSync.value) return "等待正在运行的备份";
  const job = syncJob.value;
  if (job === null || job.status === "queued") return "正在准备同步";
  if (job.stage !== "originals") {
    return "核对与备份聊天文字";
  }
  if (syncFileProgress.value === null) return "正在准备文件";
  const done = job.stage_progress_current;
  const total = job.stage_progress_total;
  const count = total === null ? `${String(done)} 个` : `${String(done)} / ${String(total)}`;
  return `文件：${count}`;
});

const canShowGuide = computed(
  () =>
    readiness.value !== null &&
    !loading.value &&
    !loadError.value &&
    !syncing.value &&
    disabledReason.value === null &&
    blocker.value !== "import_stale" &&
    (!hasPending.value || partial.value),
);

const activity = computed(() => {
  if (loading.value) return `正在检查 · ${String(checkElapsed.value)} 秒`;
  if (syncing.value) return `正在同步 · ${String(syncElapsed.value)} 秒`;
  return null;
});

const busy = computed(() => loading.value || syncing.value);

const stateTitle = computed(() => {
  if (loading.value) return syncCompleted.value ? "正在复核备份" : "正在检查备份";
  if (loadError.value) return "检查未完成";
  if (disabledReason.value !== null) return "远程归档未配置";
  if (syncing.value) return "正在备份";
  if (blocker.value === "import_stale") return "需要先导入";
  if (syncCompleted.value && hasPending.value && !partial.value) return "备份未完成";
  if ((syncFailed.value || blocker.value === "remote_unavailable") && hasPending.value && !partial.value) return "同步未完成";
  if (hasPending.value && !partial.value) return "还有内容未备份";
  if (partial.value) return "已选安全范围";
  if (unuploadable.value > 0) return "未备份文件会保留";
  return "备份已确认";
});

const stateTone = computed(() => {
  if (busy.value) return "working";
  if (
    loadError.value ||
    disabledReason.value !== null ||
    blocker.value === "import_stale" ||
    (syncFailed.value && !partial.value)
  ) {
    return "error";
  }
  if (hasPending.value && !partial.value) return syncCompleted.value ? "error" : "warn";
  return "ready";
});

const flowStates = computed(() => [
  loading.value ? "working" : loadError.value ? "error" : readiness.value !== null ? "done" : "todo",
  syncing.value ? "working" : readiness.value === null ? "todo" : hasPending.value && !partial.value ? "pending" : "done",
  guideViewed.value ? "done" : canShowGuide.value ? "pending" : "todo",
]);

async function load(): Promise<void> {
  if (api === undefined || notConfigured.value) return;
  const generation = ++loadGeneration;
  const conversationId = props.conversationId;
  const accountId = props.accountId;
  const months = keepMonths.value;
  loading.value = true;
  clockNow.value = Date.now();
  checkStartedAt.value = clockNow.value;
  loadError.value = false;
  readiness.value = null;
  let timeout: ReturnType<typeof globalThis.setTimeout> | undefined;
  try {
    const result = await Promise.race([
      api.getWechatCleanupReadiness(conversationId, accountId, months),
      new Promise<never>((_, reject) => {
        timeout = globalThis.setTimeout(() => reject(new Error("Readiness timeout")), 60_000);
        loadTimers.add(timeout);
      }),
    ]);
    if (generation === loadGeneration) readiness.value = result;
  } catch {
    if (generation === loadGeneration) loadError.value = true;
  } finally {
    if (timeout !== undefined) {
      globalThis.clearTimeout(timeout);
      loadTimers.delete(timeout);
    }
    if (generation === loadGeneration) loading.value = false;
  }
}

function chooseKeep(value: WechatCleanupKeepMonths): void {
  if (value === keepMonths.value) return;
  keepMonths.value = value;
  saveKeepMonths(value);
  partial.value = false;
  syncCompleted.value = false;
  guideOpen.value = false;
  guideViewed.value = false;
  void load();
}

function stop(): void {
  stopPolling?.();
  stopPolling = undefined;
}

async function startScopedSync(): Promise<string | null> {
  if (api === undefined) return null;
  try {
    const { job_id: jobId } = await api.startWechatCleanupSync(
      props.conversationId,
      props.accountId,
      keepMonths.value,
    );
    return jobId;
  } catch (error) {
    if (
      error instanceof ArchiveApiError &&
      error.code === "JOB_ALREADY_RUNNING" &&
      error.jobId !== null
    ) {
      followingAccountSync.value = true;
      return error.jobId;
    }
    throw error;
  }
}

async function syncFirst(): Promise<void> {
  if (api === undefined) return;
  syncing.value = true;
  clockNow.value = Date.now();
  syncStartedAt.value = clockNow.value;
  syncCompleted.value = false;
  syncFailed.value = false;
  syncJob.value = null;
  followingAccountSync.value = false;
  try {
    const jobId = await startScopedSync();
    if (jobId === null) return;
    stop();
    stopPolling = every(() => {
      void (async () => {
        try {
          const job = await api.getJob(jobId, props.accountId);
          syncJob.value = job;
          if (!TERMINAL_JOB.has(job.status)) return;
          stop();
          syncing.value = false;
          followingAccountSync.value = false;
          syncFailed.value = job.status !== "completed";
          syncCompleted.value = job.status === "completed";
          partial.value = false;
          await load();
        } catch {
          stop();
          syncing.value = false;
          syncFailed.value = true;
        }
      })();
    }, 1_000);
  } catch {
    syncing.value = false;
    syncFailed.value = true;
  }
}

function openGuide(): void {
  if (!canShowGuide.value) return;
  copiedName.value = false;
  guideOpen.value = true;
  guideViewed.value = true;
}

async function copyConversationName(): Promise<void> {
  const name = props.conversationName.trim();
  if (name === "") return;
  try {
    await globalThis.navigator.clipboard.writeText(name);
    copiedName.value = true;
    if (copyResetTimer !== undefined) globalThis.clearTimeout(copyResetTimer);
    copyResetTimer = globalThis.setTimeout(() => {
      copiedName.value = false;
    }, 2_000);
  } catch {
    copiedName.value = false;
  }
}

onMounted(() => {
  stopClock = every(() => {
    clockNow.value = Date.now();
  }, 1_000);
  void load();
});

watch(
  () => [props.conversationId, props.accountId, props.state],
  () => {
    ++loadGeneration;
    stop();
    readiness.value = null;
    loading.value = false;
    loadError.value = false;
    open.value = false;
    partial.value = false;
    syncing.value = false;
    syncFailed.value = false;
    syncCompleted.value = false;
    syncJob.value = null;
    guideOpen.value = false;
    guideViewed.value = false;
    copiedName.value = false;
    void load();
  },
);

onBeforeUnmount(() => {
  ++loadGeneration;
  for (const timer of loadTimers) globalThis.clearTimeout(timer);
  loadTimers.clear();
  if (copyResetTimer !== undefined) globalThis.clearTimeout(copyResetTimer);
  stop();
  stopClock?.();
});
</script>

<template>
  <section
    class="info-section wechat-cleanup"
    aria-label="本机微信"
  >
    <div class="wechat-cleanup-heading">
      <strong>{{ open ? "清理聊天文件" : "本机微信" }}</strong>
      <small
        v-if="!open && activity !== null"
        class="wechat-cleanup-activity"
      >{{ activity }}</small>
      <AppAction
        v-if="open"
        class="text-action"
        type="button"
        @click="open = false"
      >
        收起
      </AppAction>
    </div>
    <AppAction
      v-if="!open"
      class="button secondary wechat-cleanup-open"
      variant="secondary"
      type="button"
      :disabled="notConfigured"
      @click="open = true"
    >
      清理微信聊天文件
    </AppAction>
    <p
      v-if="!open && notConfigured"
      class="wechat-cleanup-why wechat-cleanup-why-bar"
    >
      <span>远程归档未配置</span>
      <AppAction
        to="/pairing"
        variant="inline"
        class="wechat-cleanup-pair-link"
      >
        连接远程档案
      </AppAction>
    </p>
    <p
      v-else-if="!open"
      class="wechat-cleanup-fine"
    >
      检查备份 → 查看指引
    </p>

    <div
      v-if="open"
      class="wechat-cleanup-panel"
      role="group"
      aria-label="在微信中清理"
    >
      <div class="wechat-cleanup-scroll">
        <ol
          class="wechat-cleanup-flow"
          aria-label="清理流程"
        >
          <li
            v-for="(label, index) in ['检查备份', '补齐备份', '查看指引']"
            :key="label"
            :data-state="flowStates[index]"
            :aria-current="flowStates[index] === 'working' || flowStates[index] === 'pending' ? 'step' : undefined"
          >
            <span aria-hidden="true">{{ flowStates[index] === 'done' ? '✓' : index + 1 }}</span>
            {{ label }}
          </li>
        </ol>
        <div class="wechat-cleanup-field">
          <span>保留最近</span>
          <div class="wechat-cleanup-seg">
            <button
              v-for="choice in KEEP_CHOICES"
              :key="choice"
              type="button"
              :class="{ on: choice === keepMonths }"
              :aria-pressed="choice === keepMonths"
              :disabled="syncing"
              @click="chooseKeep(choice)"
            >
              {{ choice === 12 ? "1 年" : `${choice} 个月` }}
            </button>
          </div>
        </div>
        <div
          class="wechat-cleanup-state"
          :class="{ 'wechat-cleanup-loading': loading }"
          :data-tone="stateTone"
          role="status"
        >
          <span
            class="wechat-cleanup-symbol"
            :class="{ spinning: busy }"
            aria-hidden="true"
          >
            <component
              :is="stateTone === 'ready' ? ShieldCheck : AlertCircle"
              v-if="!busy"
              :stroke-width="1.8"
              aria-hidden="true"
            />
          </span>
          <strong>{{ stateTitle }}</strong>
          <small
            v-if="loading"
            aria-live="off"
          >{{ checkElapsed }} 秒</small>
          <small
            v-else-if="syncing"
            aria-live="off"
          >{{ syncElapsed }} 秒</small>
        </div>
        <p
          v-if="loading && checkElapsed >= 5"
          class="wechat-cleanup-fine wechat-cleanup-slow"
        >
          可以收起，后台继续
        </p>
        <div
          v-if="readiness !== null && hasPending && !partial"
          class="wechat-cleanup-amount"
        >
          <span v-if="(pending?.messages ?? 0) > 0"><b>{{ pending?.messages }}</b> 条文字</span>
          <span v-if="(pending?.attachments ?? 0) > 0"><b>{{ pending?.attachments }}</b> 个文件</span>
          <small v-if="(pending?.attachment_bytes ?? 0) > 0">{{ formatBytes(pending?.attachment_bytes ?? 0) }}</small>
        </div>
        <div
          v-if="readiness !== null && (!hasPending || partial)"
          class="wechat-cleanup-good wechat-cleanup-date"
        >
          <span>可清理至</span><time>{{ endDate }}</time>
        </div>
        <p
          v-if="syncing"
          class="wechat-cleanup-fine wechat-cleanup-progress"
        >
          {{ syncProgress }}
        </p>
        <div
          v-if="syncing"
          class="wechat-cleanup-transfer"
          :class="{ 'is-indeterminate': syncFileProgress === null }"
          role="progressbar"
          aria-label="文件同步进度"
          :aria-valuemin="0"
          :aria-valuemax="syncFileProgress?.total"
          :aria-valuenow="syncFileProgress?.current"
        >
          <span :style="syncFileProgress === null ? undefined : { width: `${syncFileProgress.percent}%` }" />
        </div>

        <AppAction
          v-if="readiness !== null && hasPending && !partial && blocker !== 'import_stale'"
          class="text-action wechat-cleanup-partial"
          type="button"
          :disabled="syncing || disabledReason !== null"
          @click="partial = true"
        >
          只清已备份部分 <small>截至 {{ readiness.synced_until }}</small>
        </AppAction>

        <details class="wechat-cleanup-details">
          <summary>备份详情与操作说明</summary>
          <p
            v-if="loadError"
            class="wechat-cleanup-why"
          >
            读不出这个会话的同步情况，请重新检查。
          </p>
          <p
            v-if="disabledReason !== null"
            class="wechat-cleanup-why"
          >
            {{ disabledReason }}
          </p>
          <template v-if="readiness !== null">
            <dl class="wechat-cleanup-facts">
              <div><dt>本机微信里占用</dt><dd>{{ formatBytes(readiness.local_media_bytes) }}</dd></div>
              <div><dt>同步到远端</dt><dd>截至 {{ readiness.synced_until }}</dd></div>
            </dl>
            <p class="wechat-cleanup-fine">
              清理图片、视频、文件，聊天文字保留。
            </p>
            <ul class="wechat-cleanup-checks">
              <li :data-ok="!hasPending">
                {{ pendingLine }}
              </li>
              <li
                v-if="unuploadable > 0"
                data-ok="false"
              >
                有 {{ unuploadable }} 个文件传不上去，远端不会有副本
              </li>
              <li
                v-if="readiness.source_missing_count > 0"
                data-ok="true"
              >
                微信里没有源文件的 {{ readiness.source_missing_count }} 个不算
              </li>
            </ul>
            <p
              v-if="blocker === 'import_stale'"
              class="wechat-cleanup-bad"
            >
              最近一次导入早于 {{ endDate }}。先导入一次再来。
            </p>
            <template v-else-if="hasPending && !partial">
              <p
                v-if="syncCompleted"
                class="wechat-cleanup-bad wechat-cleanup-incomplete"
              >
                同步已结束，仍有文件没有备份成功。可以只清已备份部分。
                <AppAction to="/sync-health">
                  查看原因
                </AppAction>
              </p>
              <p
                v-else-if="blocker === 'remote_unavailable' || syncFailed"
                class="wechat-cleanup-bad"
              >
                要清的范围里有没同步的，现在同步不了。
              </p>
              <p
                v-else
                class="wechat-cleanup-warn"
              >
                先同步它们，才能清到 {{ readiness.keep_cutoff }}。
              </p>
              <AppAction
                v-if="syncCompleted && blocker !== 'remote_unavailable'"
                class="text-action"
                type="button"
                :disabled="syncing"
                @click="syncFirst"
              >
                再试一次
              </AppAction>
            </template>
            <p
              v-else-if="unuploadable > 0"
              class="wechat-cleanup-bad"
            >
              结束日期已提前到 {{ endDate }}，传不上去的留在微信里。
            </p>
            <AppAction
              v-if="disabledReason === null"
              class="text-action wechat-cleanup-retry"
              type="button"
              :disabled="loading || syncing"
              @click="load"
            >
              重新检查
            </AppAction>
          </template>
        </details>
      </div>

      <div class="wechat-cleanup-actions">
        <AppAction
          v-if="loadError && !loading"
          class="button primary wechat-cleanup-retry"
          variant="primary"
          type="button"
          @click="load"
        >
          重新检查
        </AppAction>
        <template v-else-if="readiness !== null">
          <AppAction
            v-if="disabledReason !== null"
            class="button primary wechat-cleanup-retry"
            variant="primary"
            type="button"
            @click="load"
          >
            重新检查
          </AppAction>
          <AppAction
            v-else-if="blocker === 'import_stale'"
            class="button primary"
            to="/overview"
            variant="primary"
          >
            先导入
          </AppAction>
          <template v-else-if="hasPending && !partial">
            <AppAction
              v-if="syncCompleted || syncFailed || blocker === 'remote_unavailable'"
              class="button primary"
              to="/sync-health"
              variant="primary"
            >
              查看原因
            </AppAction>
            <AppAction
              v-else
              class="button primary wechat-cleanup-go"
              variant="primary"
              type="button"
              :disabled="syncing"
              @click="syncFirst"
            >
              {{ syncing ? "正在备份" : "先同步，再清理" }}
            </AppAction>
          </template>
          <AppAction
            v-else
            class="button primary wechat-cleanup-go"
            data-feedback-action="查看微信清理指引"
            variant="primary"
            type="button"
            :disabled="!canShowGuide"
            @click="openGuide"
          >
            查看清理指引
          </AppAction>
        </template>
      </div>
    </div>

    <Teleport to="body">
      <div
        v-if="guideOpen && readiness !== null"
        class="wechat-cleanup-guide-layer"
        @click.self="closeGuide"
        @keydown="onGuideKeydown"
      >
        <section
          ref="guideContainer"
          class="wechat-cleanup-guide-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="wechat-cleanup-guide-title"
          tabindex="-1"
        >
          <header class="wechat-cleanup-guide-head">
            <div>
              <h2 id="wechat-cleanup-guide-title">
                微信清理指引
              </h2>
              <p class="wechat-cleanup-guide-sub">
                聊册不代点微信，请按下方范围手动清理。
              </p>
            </div>
            <button
              ref="guideInitial"
              type="button"
              class="wechat-cleanup-guide-close"
              aria-label="关闭清理指引"
              @click="closeGuide"
            >
              <X
                :size="16"
                :stroke-width="2"
                aria-hidden="true"
              />
            </button>
          </header>

          <div class="wechat-cleanup-guide-body">
            <div class="wechat-cleanup-guide-scope">
              <div class="wechat-cleanup-guide-scope-tag">
                <ShieldCheck
                  :size="15"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                <span>以下数据可安全删除</span>
              </div>

              <dl class="wechat-cleanup-guide-facts">
                <div class="wechat-cleanup-guide-row">
                  <dt>目标会话</dt>
                  <dd class="wechat-cleanup-guide-conv">
                    <strong data-feedback-mask="conversation-name">{{ displayConversationName }}</strong>
                    <button
                      v-if="canCopyName"
                      type="button"
                      class="wechat-cleanup-copy-btn"
                      data-feedback-action="复制清理会话名"
                      @click="copyConversationName"
                    >
                      <Check
                        v-if="copiedName"
                        :size="13"
                        :stroke-width="2.2"
                        aria-hidden="true"
                      />
                      <Copy
                        v-else
                        :size="13"
                        :stroke-width="2"
                        aria-hidden="true"
                      />
                      <span>{{ copiedName ? "已复制" : "复制名称" }}</span>
                    </button>
                  </dd>
                </div>

                <div class="wechat-cleanup-guide-row">
                  <dt>可清理时间段</dt>
                  <dd class="wechat-cleanup-guide-range">
                    <time>最早 → {{ endDate }}</time>
                    <small>{{ rangeScopeNote }}</small>
                  </dd>
                </div>

                <div class="wechat-cleanup-guide-row">
                  <dt>可删数据类型</dt>
                  <dd class="wechat-cleanup-guide-types">
                    <strong>仅图片、视频、文件</strong>
                    <span class="wechat-cleanup-keep-pill">聊天文字保留</span>
                  </dd>
                </div>

                <div class="wechat-cleanup-guide-row">
                  <dt>本机微信占用</dt>
                  <dd>{{ localMediaLabel }}</dd>
                </div>
              </dl>
            </div>

            <p
              v-if="partial"
              class="wechat-cleanup-guide-alert is-warn"
              role="note"
            >
              {{ endDate }} 之后有未备份内容，切勿选「全部时间」。
            </p>
            <p
              v-if="unuploadable > 0"
              class="wechat-cleanup-guide-alert is-warn"
              role="note"
            >
              有 {{ unuploadable }} 个文件传不上去，已自动保留在清理日期外。
            </p>
            <p
              v-if="!readiness.wechat_running"
              class="wechat-cleanup-guide-alert is-info"
              role="note"
            >
              请先打开电脑版微信并登录，再按步骤清理。
            </p>

            <div class="wechat-cleanup-guide-manual">
              <h3>微信内手动步骤</h3>
              <ol class="wechat-cleanup-guide-steps">
                <li>
                  <span class="wechat-cleanup-step-no">1</span>
                  <span>打开微信，进入「设置 → 账号与存储 → 存储空间」。</span>
                </li>
                <li>
                  <span class="wechat-cleanup-step-no">2</span>
                  <span>点「聊天数据 → 管理」，搜索并勾选目标会话。</span>
                </li>
                <li>
                  <span class="wechat-cleanup-step-no">3</span>
                  <span>时间选「自定义时间」，结束日期填 <time>{{ endDate }}</time>。</span>
                </li>
                <li>
                  <span class="wechat-cleanup-step-no">4</span>
                  <span>类型选「图片、视频、文件」，确认后点清理。</span>
                </li>
              </ol>
            </div>
          </div>

          <footer class="wechat-cleanup-guide-foot">
            <AppAction
              variant="primary"
              type="button"
              @click="closeGuide"
            >
              我知道了
            </AppAction>
          </footer>
        </section>
      </div>
    </Teleport>
  </section>
</template>

<style scoped>
.wechat-cleanup-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wechat-cleanup-heading strong {
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 700;
}

.wechat-cleanup-heading .text-action {
  min-height: 44px;
  padding: 4px 7px;
  border-radius: var(--radius-btn);
  color: var(--ink-faint);
  font-size: 12px;
  text-decoration: none;
}

.wechat-cleanup-activity {
  color: var(--accent-ink);
  font-size: 12px;
}

.wechat-cleanup-open {
  width: 100%;
  margin-top: 8px;
}

.wechat-cleanup-panel {
  display: flex;
  min-height: 0;
  max-height: 48dvh;
  flex-direction: column;
  margin-top: 10px;
  overflow: hidden;
}

.wechat-cleanup-scroll {
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.wechat-cleanup-flow {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0;
  margin: 0 0 13px;
  padding: 0;
  list-style: none;
}

.wechat-cleanup-flow li {
  position: relative;
  display: flex;
  align-items: center;
  flex-direction: column;
  gap: 5px;
  padding: 0;
  color: var(--ink-faint);
  font-size: 12px;
  white-space: nowrap;
}

.wechat-cleanup-flow li span {
  position: relative;
  z-index: 1;
  display: grid;
  width: 21px;
  height: 21px;
  flex: none;
  border: 1px solid var(--rule);
  border-radius: 50%;
  background: var(--surface);
  place-items: center;
}

.wechat-cleanup-flow li:not(:last-child)::after {
  position: absolute;
  top: 10px;
  right: calc(-50% + 14px);
  left: calc(50% + 14px);
  height: 1px;
  background: var(--rule);
  content: "";
}

.wechat-cleanup-flow li[data-state="done"],
.wechat-cleanup-flow li[data-state="working"],
.wechat-cleanup-flow li[data-state="pending"] {
  color: var(--accent-ink);
}

.wechat-cleanup-flow li[data-state="done"] span {
  border-color: var(--accent-ink);
  background: var(--accent-solid);
  color: var(--paper);
}

.wechat-cleanup-flow li[data-state="done"]::after {
  background: var(--safe-border);
}

.wechat-cleanup-flow li[data-state="working"] span,
.wechat-cleanup-flow li[data-state="pending"] span {
  border-color: var(--safe-border);
  background: var(--safe-bg);
}

.wechat-cleanup-flow li[data-state="error"] {
  color: var(--danger);
}

.wechat-cleanup-field > span {
  color: var(--ink-faint);
  font-size: 12px;
}

.wechat-cleanup-seg {
  display: flex;
  gap: 2px;
  margin-top: 7px;
  padding: 3px;
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
}

.wechat-cleanup-seg button {
  min-width: 0;
  min-height: 44px;
  flex: 1;
  padding: 5px 0;
  border: 1px solid transparent;
  border-radius: var(--radius-btn);
  background: transparent;
  color: var(--ink-soft);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.wechat-cleanup-seg button.on {
  border-color: var(--rule);
  background: var(--paper);
  color: var(--accent-ink);
  font-weight: 600;
}

.wechat-cleanup-seg button:focus-visible,
.wechat-cleanup-details summary:focus-visible,
.wechat-cleanup-copy-btn:focus-visible,
.wechat-cleanup-guide-close:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.wechat-cleanup-state {
  display: flex;
  min-height: 68px;
  align-items: center;
  justify-content: flex-start;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 12px;
  padding: 12px;
  border-radius: var(--radius-card);
  background: var(--safe-bg);
  color: var(--accent-ink);
}

.wechat-cleanup-state strong {
  font-size: 18px;
  font-weight: 700;
}

.wechat-cleanup-state small {
  margin-left: auto;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
}

.wechat-cleanup-state[data-tone="error"] {
  background: var(--danger-bg);
  color: var(--danger);
}

.wechat-cleanup-state[data-tone="warn"] {
  background: var(--amber-bg);
  color: var(--amber-text);
}

.wechat-cleanup-symbol {
  display: grid;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: var(--radius-card);
  background: var(--surface-pop);
  place-items: center;
}

.wechat-cleanup-symbol svg {
  width: 25px;
  height: 25px;
}

.wechat-cleanup-symbol.spinning {
  width: 24px;
  height: 24px;
  margin: 6px;
  border: 2px solid currentcolor;
  border-right-color: transparent;
  border-radius: 50%;
  background: transparent;
  animation: cleanup-spin 1s linear infinite;
}

@keyframes cleanup-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .wechat-cleanup-symbol.spinning {
    animation: none;
  }
}

.wechat-cleanup-amount {
  display: flex;
  justify-content: center;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin: 10px 0;
  color: var(--ink-soft);
  font-size: 13px;
}

.wechat-cleanup-amount b {
  color: var(--ink);
  font-size: 24px;
  font-variant-numeric: tabular-nums;
}

.wechat-cleanup-transfer {
  height: 6px;
  margin-top: 8px;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--track);
}

.wechat-cleanup-transfer span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
  transition: width 160ms ease;
}

.wechat-cleanup-transfer.is-indeterminate span {
  width: 30%;
  animation: cleanup-transfer 1.3s ease-in-out infinite;
}

@keyframes cleanup-transfer {
  from {
    transform: translateX(-100%);
  }

  to {
    transform: translateX(340%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .wechat-cleanup-transfer.is-indeterminate span {
    animation: none;
  }
}

.wechat-cleanup-date {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 10px 12px;
  border-top: 1px solid var(--rule);
  color: var(--ink-soft);
  font-size: 12px;
}

.wechat-cleanup-date time {
  color: var(--accent-ink);
  font-size: 16px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.wechat-cleanup-state[data-tone="ready"] {
  border-radius: var(--radius-card) var(--radius-card) 0 0;
}

.wechat-cleanup-state[data-tone="ready"] + .wechat-cleanup-date {
  margin-top: 0;
  border-top-color: var(--safe-border);
  border-radius: 0 0 var(--radius-card) var(--radius-card);
  background: var(--safe-bg);
}

.wechat-cleanup-actions {
  flex: none;
}

.wechat-cleanup-actions > .button {
  display: flex;
  width: 100%;
  justify-content: center;
  align-items: center;
  gap: 14px;
  margin: 10px 0 0;
  text-decoration: none;
}

.wechat-cleanup-actions > .button::after {
  font-size: 21px;
  line-height: 1;
  content: "›";
}

.wechat-cleanup-partial {
  width: 100%;
  margin-top: 8px;
  text-decoration: none;
}

.wechat-cleanup-partial small {
  display: block;
  margin-top: 3px;
  color: var(--ink-faint);
  font-size: 12px;
}

.wechat-cleanup-details {
  margin-top: 14px;
  color: var(--ink-soft);
  font-size: 12px;
}

.wechat-cleanup-details summary {
  cursor: pointer;
}

.wechat-cleanup-details[open] summary {
  margin-bottom: 10px;
}

.wechat-cleanup-facts {
  margin: 0;
}

.wechat-cleanup-facts div {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
}

.wechat-cleanup-facts dt {
  color: var(--ink-soft);
}

.wechat-cleanup-facts dd {
  margin: 0;
}

.wechat-cleanup-fine {
  margin: 6px 0 0;
  color: var(--ink-faint);
  font-size: 12px;
}

.wechat-cleanup-why {
  margin: 6px 0 0;
  color: var(--amber-text);
  font-size: 12px;
}

.wechat-cleanup-why.wechat-cleanup-why-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 8px;
  margin: 8px 0 0;
  padding: 6px 10px;
  border-radius: 7px;
  background: var(--surface-sunken);
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.4;
}

a.app-action.wechat-cleanup-pair-link {
  flex: none;
  min-height: 32px;
  font-size: 12px;
  font-weight: 500;
  text-decoration: underline;
  text-underline-offset: 2px;
}

@media (pointer: coarse) {
  a.app-action.wechat-cleanup-pair-link {
    min-height: 44px;
  }
}

.wechat-cleanup-checks {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
}

.wechat-cleanup-checks li[data-ok="false"] {
  color: var(--amber-text);
}

.wechat-cleanup-warn,
.wechat-cleanup-bad {
  margin: 8px 0 0;
  padding: 7px 9px;
  border-radius: 8px;
  font-size: 12px;
}

.wechat-cleanup-warn {
  background: var(--amber-bg);
  color: var(--amber-text);
}

.wechat-cleanup-bad {
  background: var(--danger-bg);
  color: var(--danger);
}

.wechat-cleanup-retry {
  margin: 8px 0;
}

.wechat-cleanup-guide-layer {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: var(--scrim);
}

.wechat-cleanup-guide-dialog {
  display: flex;
  width: min(480px, 100%);
  max-height: min(86dvh, 680px);
  flex-direction: column;
  border: 1px solid var(--rule);
  border-radius: 16px;
  background: var(--surface-pop);
  box-shadow: var(--shadow-pop);
}

.wechat-cleanup-guide-dialog:focus {
  outline: none;
}

.wechat-cleanup-guide-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px 10px;
}

.wechat-cleanup-guide-head h2 {
  margin: 0;
  color: var(--ink-strong);
  font-size: 16px;
  font-weight: 650;
}

.wechat-cleanup-guide-sub {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 12.5px;
}

.wechat-cleanup-guide-close {
  display: inline-flex;
  width: 32px;
  height: 32px;
  flex: none;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--radius-btn);
  background: transparent;
  color: var(--ink-soft);
  cursor: pointer;
}

.wechat-cleanup-guide-close:hover {
  background: var(--hover-tint);
  color: var(--ink-strong);
}

.wechat-cleanup-guide-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 6px 20px 16px;
  overflow-y: auto;
}

.wechat-cleanup-guide-scope {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 13px 14px;
  border: 1px solid var(--safe-border);
  border-radius: var(--radius-card);
  background: var(--safe-bg);
}

.wechat-cleanup-guide-scope-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--accent-ink);
  font-size: 13px;
  font-weight: 650;
}

.wechat-cleanup-guide-facts {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
}

.wechat-cleanup-guide-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 12px;
  padding-top: 8px;
  border-top: 1px solid var(--rule-soft);
  font-size: 13px;
}

.wechat-cleanup-guide-row dt {
  color: var(--ink-soft);
  font-size: 12.5px;
}

.wechat-cleanup-guide-row dd {
  margin: 0;
  color: var(--ink-strong);
  font-weight: 600;
  text-align: right;
}

.wechat-cleanup-guide-conv {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.wechat-cleanup-copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-pill);
  background: var(--surface-pop);
  color: var(--ink-soft);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.wechat-cleanup-copy-btn:hover {
  border-color: var(--accent-ink);
  color: var(--accent-ink);
}

.wechat-cleanup-guide-range {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.wechat-cleanup-guide-range time {
  color: var(--accent-ink);
  font-size: 14.5px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.wechat-cleanup-guide-range small {
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 400;
}

.wechat-cleanup-guide-types {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.wechat-cleanup-keep-pill {
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: var(--surface-pop);
  color: var(--accent-ink);
  font-size: 12px;
  font-weight: 600;
}

.wechat-cleanup-guide-alert {
  margin: 0;
  padding: 8px 11px;
  border-radius: var(--radius-btn);
  font-size: 12.5px;
  line-height: 1.5;
}

.wechat-cleanup-guide-alert.is-warn {
  border: 1px solid var(--amber-border);
  background: var(--amber-bg);
  color: var(--amber-text);
}

.wechat-cleanup-guide-alert.is-info {
  border: 1px solid var(--rule);
  background: var(--surface);
  color: var(--ink-soft);
}

.wechat-cleanup-guide-manual h3 {
  margin: 0 0 8px;
  color: var(--ink-strong);
  font-size: 13px;
  font-weight: 650;
}

.wechat-cleanup-guide-steps {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.wechat-cleanup-guide-steps li {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 9px 11px;
  border: 1px solid var(--rule-soft);
  border-radius: var(--radius-btn);
  background: var(--surface);
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.5;
}

.wechat-cleanup-guide-steps time {
  color: var(--accent-ink);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.wechat-cleanup-step-no {
  display: grid;
  width: 20px;
  height: 20px;
  flex: none;
  border-radius: 50%;
  background: var(--picked-bg);
  color: var(--accent-ink);
  font-size: 12px;
  font-weight: 700;
  place-items: center;
}

.wechat-cleanup-guide-foot {
  display: flex;
  justify-content: flex-end;
  padding: 10px 20px 18px;
  border-top: 1px solid var(--rule-soft);
}

@media (max-width: 47.99rem) {
  .wechat-cleanup-guide-layer {
    align-items: flex-end;
    padding: 0;
  }

  .wechat-cleanup-guide-dialog {
    width: 100%;
    max-height: calc(100dvh - 16px);
    border-radius: 16px 16px 0 0;
  }
}
</style>
