<script setup lang="ts">
import {
  CheckCircle2,
  Eye,
  FileText,
  Image,
  MapPin,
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
import { formatConversationListTime } from "@/utils/time";

const props = defineProps<{
  accountId: string | null;
  uncachedItemCount: number;
  uncachedAttachmentCount: number;
  uncachedOnly: boolean;
}>();

const emit = defineEmits<{
  "update:uncachedOnly": [value: boolean];
  locate: [favoriteId: string];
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
  manualGuides,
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

const onLocateItem = (favoriteId: string): void => {
  closePanel();
  emit("locate", favoriteId);
};
</script>

<template>
  <div
    v-if="showSidebarBar"
    class="fav-preload-bar"
    :class="{ 'is-running': session?.state === 'running', 'is-paused': session?.state === 'paused' }"
  >
    <div class="fav-preload-bar-text">
      <template v-if="session?.state === 'running'">
        <strong>后台监听入库中</strong>
        <span>已补齐 {{ session.recovered_count }} 个</span>
      </template>
      <template v-else-if="session?.state === 'paused'">
        <strong>后台监听已暂停</strong>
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
              先从聊天归档免点回填，其余项按下方位置在微信里点开即可入库。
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
                  {{ session.state === "running" ? "后台监听中" : "监听已暂停" }}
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
                    (sessionProgressPercent === null || sessionProgressPercent === 0),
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
                继续监听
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
                  @click="onStart"
                >
                  开启
                </AppAction>
              </div>
            </div>
          </template>

          <section
            v-if="manualGuides.length > 0"
            class="fav-preload-guides"
            aria-label="微信手动点开位置指引"
          >
            <div class="fav-preload-guides-head">
              <div class="fav-preload-guides-title">
                <MapPin
                  :size="14"
                  :stroke-width="2"
                  aria-hidden="true"
                />
                <h3>微信手动点开位置</h3>
              </div>
              <span
                class="fav-preload-guides-note"
                :class="{ 'is-warn': summary !== null && !summary.wechat_running }"
              >
                {{ summary !== null && !summary.wechat_running ? "请先打开电脑版微信" : "不代点微信" }}
              </span>
            </div>

            <div
              v-for="group in manualGuides"
              :key="group.category_key"
              class="fav-preload-guide-group"
            >
              <div class="fav-preload-guide-group-head">
                <strong class="fav-preload-guide-tab">{{ group.wechat_tab }}</strong>
                <span class="fav-preload-guide-counts">
                  {{ group.item_count }} 条 · {{ group.attachment_count }} 个
                  <template v-if="group.total_bytes > 0">
                    · {{ formatBytes(group.total_bytes) }}
                  </template>
                </span>
              </div>
              <p class="fav-preload-guide-hint">
                {{ group.action_hint }}
              </p>

              <ul class="fav-preload-guide-items">
                <li
                  v-for="item in group.items"
                  :key="item.favorite_id"
                  class="fav-preload-guide-item"
                >
                  <div class="fav-preload-guide-item-copy">
                    <strong
                      class="fav-preload-guide-item-title"
                      data-feedback-mask="message-preview"
                    >{{ item.title }}</strong>
                    <div class="fav-preload-guide-item-meta">
                      <span
                        v-if="item.source_display_name !== ''"
                        data-feedback-mask="conversation-name"
                      >{{ item.source_display_name }}</span>
                      <span>{{ formatConversationListTime(item.favorited_at) }}</span>
                      <span>缺 {{ item.uncached_attachment_count }} 个</span>
                      <span v-if="item.uncached_bytes > 0">{{ formatBytes(item.uncached_bytes) }}</span>
                    </div>
                  </div>
                  <button
                    type="button"
                    class="fav-preload-locate-btn"
                    data-feedback-action="定位待补齐收藏"
                    @click="onLocateItem(item.favorite_id)"
                  >
                    查看
                  </button>
                </li>
              </ul>

              <p
                v-if="group.truncated > 0"
                class="fav-preload-guide-more"
              >
                还有 {{ group.truncated }} 条未展开，请筛「仅看未缓存」查看。
              </p>
            </div>
          </section>
        </div>
      </section>
    </div>
  </Teleport>
</template>
