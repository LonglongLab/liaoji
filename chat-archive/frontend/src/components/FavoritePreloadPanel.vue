<script setup lang="ts">
import {
  CheckCircle2,
  Eye,
  FileText,
  Image,
  Pause,
  Play,
  RefreshCw,
  Square,
  X,
} from "@lucide/vue";
import { computed, toRef } from "vue";

import SettingsTip from "@/components/SettingsTip.vue";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { useFavoritePreload } from "@/composables/useFavoritePreload";
import { useModalFocus } from "@/composables/useModalFocus";
import { preloadReasonCopy, preloadStepCopy } from "@/lib/favoritePreloadCopy";
import { formatBytes } from "@/utils/format";

const props = defineProps<{
  accountId: string | null;
  uncachedItemCount: number;
  uncachedAttachmentCount: number;
  uncachedOnly: boolean;
}>();

const emit = defineEmits<{
  "update:uncachedOnly": [value: boolean];
  updated: [];
}>();

const {
  open,
  loadingSummary,
  summary,
  session,
  backfillBusy,
  backfillReceipt,
  actionBusy,
  panelError,
  terminalDismissed,
  isActiveSession,
  isTerminalSession,
  otherUncachedCount,
  effectiveBackfillCandidates,
  recommendedAction,
  sessionProgressPercent,
  openPanel,
  closePanel,
  onBackfill,
  onStart,
  onPause,
  onResume,
  onStop,
} = useFavoritePreload(toRef(props, "accountId"), () => emit("updated"));

const { container, initial, onKeydown } = useModalFocus(open, closePanel);
void container;
void initial;

const showSidebarBar = computed(
  () =>
    props.accountId !== null &&
    (props.uncachedAttachmentCount > 0 || props.uncachedOnly || isActiveSession.value),
);
</script>

<template>
  <div
    v-if="showSidebarBar"
    class="fav-preload-bar"
    :class="{ 'is-running': session?.state === 'running', 'is-paused': session?.state === 'paused' }"
  >
    <div class="fav-preload-bar-text">
      <template v-if="session?.state === 'running'">
        <strong>{{ session.mode === "auto_media" ? "正在预热图片与视频" : "后台监听入库中" }}</strong>
        <span>已补齐 {{ session.recovered_count }} 个</span>
      </template>
      <template v-else-if="session?.state === 'paused'">
        <strong>{{ session.mode === "watch_only" ? "后台监听已暂停" : "预热已礼貌暂停" }}</strong>
        <span>已补齐 {{ session.recovered_count }} 个</span>
      </template>
      <template v-else>
        <strong>{{ uncachedItemCount }} 条原件未缓存</strong>
        <span>共 {{ uncachedAttachmentCount }} 个附件</span>
      </template>
    </div>

    <div class="fav-preload-bar-actions">
      <button
        type="button"
        class="fav-preload-filter-btn"
        :class="{ 'is-active': uncachedOnly }"
        :aria-pressed="uncachedOnly ? 'true' : 'false'"
        data-feedback-action="筛选未缓存收藏"
        @click="emit('update:uncachedOnly', !uncachedOnly)"
      >
        {{ uncachedOnly ? "显示全部" : "仅看未缓存" }}
      </button>
      <button
        type="button"
        class="fav-preload-open-btn"
        data-feedback-action="打开补齐收藏原件"
        @click="openPanel"
      >
        {{ isActiveSession ? "查看进度" : "补齐原件" }}
      </button>
    </div>
  </div>

  <Teleport to="body">
    <div
      v-if="open"
      class="fav-preload-layer"
      @click.self="closePanel"
      @keydown="onKeydown"
    >
      <section
        ref="container"
        class="fav-preload-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="fav-preload-title"
        tabindex="-1"
      >
        <header class="fav-preload-head">
          <div class="fav-preload-title-row">
            <h2 id="fav-preload-title">
              补齐收藏原件
            </h2>
            <SettingsTip label="补齐说明">
              补齐后会自动随同步进入远程归档，全端均可查看；可先从聊天归档免点回填，其余项开启监听后在微信里点开即可自动入库。
            </SettingsTip>
          </div>
          <button
            ref="initial"
            type="button"
            class="fav-preload-close"
            aria-label="关闭补齐原件面板"
            @click="closePanel"
          >
            <X
              :size="16"
              :stroke-width="2"
              aria-hidden="true"
            />
          </button>
        </header>

        <div class="fav-preload-body">
          <AppNotice
            v-if="panelError !== null"
            tone="danger"
            layout="bar"
            dismissible
            @dismiss="panelError = null"
          >
            {{ panelError }}
          </AppNotice>

          <div
            v-if="isActiveSession && session !== null"
            class="fav-preload-session"
            :class="`is-${session.state}`"
          >
            <div class="fav-preload-session-head">
              <div class="fav-preload-session-title">
                <span
                  class="fav-preload-dot"
                  :class="`is-${session.state}`"
                  aria-hidden="true"
                />
                <strong>
                  {{
                    session.state === "running"
                      ? session.mode === "auto_media"
                        ? "自动帮点中"
                        : "后台监听中"
                      : session.mode === "watch_only"
                        ? "监听已暂停"
                        : "已暂停"
                  }}
                </strong>
              </div>
              <span class="fav-preload-session-counts">
                已补 {{ session.recovered_count }} · 剩 {{ session.remaining_uncached_count }}
              </span>
            </div>

            <div
              class="fav-preload-progress"
              role="progressbar"
              :aria-valuenow="sessionProgressPercent ?? undefined"
              aria-valuemin="0"
              aria-valuemax="100"
            >
              <div
                class="fav-preload-progress-fill"
                :class="{
                  'is-indeterminate':
                    session.state === 'running' &&
                    (session.mode === 'watch_only' || sessionProgressPercent === null || sessionProgressPercent === 0),
                }"
                :style="
                  sessionProgressPercent !== null && sessionProgressPercent > 0
                    ? { width: `${String(sessionProgressPercent)}%` }
                    : undefined
                "
              />
            </div>

            <p
              class="fav-preload-session-copy"
              :class="{ 'is-paused': session.state === 'paused' && session.reason !== null }"
            >
              {{
                session.state === "running"
                  ? preloadStepCopy(session.step)
                  : preloadReasonCopy(session.state, session.reason) ?? "可随时点击继续"
              }}
            </p>

            <div class="fav-preload-session-actions">
              <AppAction
                class="button quiet"
                data-feedback-action="停止收藏预热"
                variant="quiet"
                :disabled="actionBusy"
                @click="onStop"
              >
                <Square
                  :size="13"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                停止
              </AppAction>
              <AppAction
                v-if="session.state === 'running'"
                data-feedback-action="暂停收藏预热"
                variant="secondary"
                :disabled="actionBusy"
                @click="onPause"
              >
                <Pause
                  :size="14"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                暂停
              </AppAction>
              <AppAction
                v-if="session.state === 'paused'"
                data-feedback-action="继续收藏预热"
                variant="primary"
                :disabled="actionBusy"
                @click="onResume"
              >
                <Play
                  :size="14"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                {{ session.mode === "watch_only" ? "继续监听" : "继续" }}
              </AppAction>
            </div>
          </div>

          <template v-else>
            <div
              v-if="isTerminalSession && session !== null"
              class="fav-preload-banner"
              :class="`is-${session.state}`"
              role="status"
            >
              <span class="fav-preload-banner-text">
                {{ preloadReasonCopy(session.state, session.reason) ?? "任务已结束" }}
                <template v-if="session.recovered_count > 0">
                  · 已补 {{ session.recovered_count }} 个
                </template>
              </span>
              <button
                type="button"
                class="fav-preload-banner-close"
                aria-label="收起状态提示"
                @click="terminalDismissed = true"
              >
                <X
                  :size="13"
                  :stroke-width="2"
                  aria-hidden="true"
                />
              </button>
            </div>

            <div
              v-if="summary !== null"
              class="fav-preload-overview"
              :class="{ 'is-done': summary.uncached_attachment_count === 0 }"
            >
              <span
                v-if="summary.uncached_attachment_count === 0"
                class="fav-preload-overview-done"
              >
                <CheckCircle2
                  :size="16"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                <strong>全部原件已缓存</strong>
              </span>
              <template v-else>
                <div class="fav-preload-overview-main">
                  <strong>{{ summary.uncached_attachment_count }}</strong>
                  <span>未缓存</span>
                  <span class="fav-preload-overview-size">· {{ formatBytes(summary.uncached_bytes) }}</span>
                </div>
                <div class="fav-preload-overview-chips">
                  <span
                    class="fav-preload-chip"
                    :title="`单图 / 单视频 ${String(summary.uncached_media_attachment_count)} 个`"
                    :aria-label="`单图与单视频 ${String(summary.uncached_media_attachment_count)} 个`"
                  >
                    <Image
                      :size="13"
                      :stroke-width="1.9"
                      aria-hidden="true"
                    />
                    {{ summary.uncached_media_attachment_count }}
                  </span>
                  <span
                    v-if="otherUncachedCount > 0"
                    class="fav-preload-chip"
                    :title="`聊天记录 / 文件 ${String(otherUncachedCount)} 个`"
                    :aria-label="`聊天记录与文件 ${String(otherUncachedCount)} 个`"
                  >
                    <FileText
                      :size="13"
                      :stroke-width="1.9"
                      aria-hidden="true"
                    />
                    {{ otherUncachedCount }}
                  </span>
                </div>
              </template>
            </div>

            <div
              v-else-if="loadingSummary"
              class="fav-preload-overview is-loading"
              role="status"
            >
              <span>正在统计未缓存附件…</span>
            </div>

            <div class="fav-preload-list">
              <div
                class="fav-preload-row"
                :class="{ 'is-recommended': recommendedAction === 'backfill' }"
              >
                <span
                  class="fav-preload-row-icon"
                  aria-hidden="true"
                >
                  <RefreshCw
                    :size="16"
                    :stroke-width="1.9"
                    :class="{ 'fav-spin': backfillBusy }"
                  />
                </span>
                <div class="fav-preload-row-copy">
                  <div class="fav-preload-row-title">
                    <span>从聊天归档回填</span>
                    <span
                      v-if="effectiveBackfillCandidates > 0"
                      class="fav-preload-badge is-accent"
                    >
                      可补 {{ effectiveBackfillCandidates }}
                    </span>
                  </div>
                  <span
                    v-if="backfillReceipt !== null"
                    class="fav-preload-row-sub"
                    :class="{ 'is-ok': backfillReceipt.recovered_count > 0 }"
                    role="status"
                  >
                    {{
                      backfillReceipt.recovered_count > 0
                        ? `已补 ${String(backfillReceipt.recovered_count)} 个`
                        : "未匹配到新原件"
                    }}
                  </span>
                  <span
                    v-else
                    class="fav-preload-row-sub"
                  >
                    免点微信
                  </span>
                </div>
                <AppAction
                  class="fav-preload-row-btn"
                  data-feedback-action="零点击回填收藏"
                  :variant="recommendedAction === 'backfill' ? 'primary' : 'secondary'"
                  :disabled="accountId === null || backfillBusy || loadingSummary"
                  @click="onBackfill"
                >
                  {{ backfillBusy ? "回填中…" : "回填" }}
                </AppAction>
              </div>

              <div
                class="fav-preload-row"
                :class="{ 'is-recommended': recommendedAction === 'watch_only' }"
              >
                <span
                  class="fav-preload-row-icon"
                  aria-hidden="true"
                >
                  <Eye
                    :size="16"
                    :stroke-width="1.9"
                  />
                </span>
                <div class="fav-preload-row-copy">
                  <div class="fav-preload-row-title">
                    <span>边看微信边入库</span>
                  </div>
                  <span class="fav-preload-row-sub">
                    手动点开自动保存
                  </span>
                </div>
                <AppAction
                  class="fav-preload-row-btn"
                  data-feedback-action="监听收藏原件入库"
                  :variant="recommendedAction === 'watch_only' ? 'primary' : 'secondary'"
                  :disabled="
                    accountId === null ||
                      actionBusy ||
                      (summary !== null && summary.uncached_attachment_count === 0)
                  "
                  @click="onStart('watch_only')"
                >
                  开启
                </AppAction>
              </div>
            </div>
          </template>
        </div>
      </section>
    </div>
  </Teleport>
</template>
