<script setup lang="ts">
import { ArrowLeft, Download, ExternalLink, FileText, Globe, Video } from "@lucide/vue";
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";

import type { ArchiveApi, FavoriteDetail } from "@/api/archiveApi";
import FavoriteAttachmentsSection from "@/components/FavoriteAttachmentsSection.vue";
import FavoriteRecordThread from "@/components/FavoriteRecordThread.vue";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import {
  buildFavoriteStructuredCard,
  extractFavoriteAttachmentId,
  extractFavoriteFinder,
  extractFavoriteLink,
  extractFavoriteRecords,
  extractFavoriteUnsupported,
  finderKindLabel,
  formatFavoriteHost,
  isSafeExternalUrl,
  sanitizeFavoriteHtml,
} from "@/lib/favorites";
import { formatDateTimeSeparator } from "@/utils/time";

const props = withDefaults(
  defineProps<{
    api: ArchiveApi;
    accountId: string;
    detail: FavoriteDetail | null;
    loading: boolean;
    errorText: string | null;
    exporting: boolean;
    fetchingArticle: boolean;
    articleErrorText: string | null;
    mode?: "local" | "remote";
  }>(),
  { mode: "local" },
);

const emit = defineEmits<{
  back: [];
  jumpSource: [jump: { conversationId: string; messageId: string | null }];
  exportSingle: [favoriteId: string];
  fetchArticle: [favoriteId: string];
  retryDetail: [];
  selectTag: [tag: string];
}>();

const noteHtmlRef = ref<HTMLElement | null>(null);
const attachmentsSectionRef = ref<{ openMediaById: (id: string) => void } | null>(null);
const hydratedBlobUrls: string[] = [];

const revokeNoteBlobs = (): void => {
  while (hydratedBlobUrls.length > 0) {
    const url = hydratedBlobUrls.pop();
    if (url !== undefined) URL.revokeObjectURL(url);
  }
};

const records = computed(() => (props.detail === null ? [] : extractFavoriteRecords(props.detail)));
const canJumpSource = computed(
  () =>
    props.detail?.source_jump !== null &&
    props.detail?.source_jump !== undefined &&
    props.detail.source_jump.message_id !== null,
);
const linkPayload = computed(() => {
  if (props.detail === null) return null;
  if (props.detail.fav_type !== 5 && props.detail.fav_type !== 7 && props.detail.source_url === null) {
    return null;
  }
  return extractFavoriteLink(props.detail);
});
const finderPayload = computed(() => (props.detail === null ? null : extractFavoriteFinder(props.detail)));
const unsupportedPayload = computed(() =>
  props.detail === null ? null : extractFavoriteUnsupported(props.detail),
);
const structuredCard = computed(() =>
  props.detail === null ? null : buildFavoriteStructuredCard(props.detail),
);

const sanitizedNoteHtml = computed(() =>
  props.detail === null ? "" : sanitizeFavoriteHtml(props.detail.note_html_sanitized),
);

const inlineImageIds = computed<string[]>(() => {
  const detail = props.detail;
  if (detail === null) return [];
  const ids = new Set<string>();
  const noteHtml = sanitizedNoteHtml.value;
  if (noteHtml !== "") {
    const referencedIds = new Set<string>();
    for (const match of noteHtml.matchAll(/data-fav-src=["']([^"']+)["']/g)) {
      const attId = match[1] === undefined ? null : extractFavoriteAttachmentId(match[1]);
      if (attId !== null) referencedIds.add(attId);
    }
    for (const att of detail.attachments) {
      if (att.kind === "image" && referencedIds.has(att.id)) ids.add(att.id);
    }
  }
  if (records.value.length > 0) {
    const recordDataIds = new Set(
      records.value.map((entry) => entry.dataId).filter((id): id is string => id !== null && id !== ""),
    );
    for (const att of detail.attachments) {
      if (
        (att.kind === "image" || att.kind === "emoji") &&
        att.cache_status === "ready" &&
        att.data_id !== null &&
        recordDataIds.has(att.data_id)
      ) {
        ids.add(att.id);
      }
    }
  }
  return [...ids];
});
const articleSnapshot = computed(() => props.detail?.article_snapshot ?? null);
const sanitizedArticleHtml = computed(() =>
  articleSnapshot.value?.status === "ready"
    ? sanitizeFavoriteHtml(articleSnapshot.value.content_html_sanitized)
    : "",
);
const showPlainText = computed(() => {
  const detail = props.detail;
  if (detail === null) return false;
  if (sanitizedNoteHtml.value !== "" || records.value.length > 0) return false;
  if (
    linkPayload.value !== null ||
    finderPayload.value !== null ||
    unsupportedPayload.value !== null ||
    structuredCard.value !== null
  ) {
    return false;
  }
  const text = detail.content_text.trim();
  if (text === "") return false;
  if (detail.attachments.length > 0 && text === detail.title.trim()) return false;
  return true;
});

let loadGeneration = 0;

const resolveNoteImageUrl = async (src: string): Promise<string | null> => {
  if (props.mode !== "remote") return src;
  const attId = extractFavoriteAttachmentId(src);
  const att = attId === null ? undefined : props.detail?.attachments.find((item) => item.id === attId);
  if (att?.blob_id === null || att?.blob_id === undefined) return null;
  const signed = await props.api.getRemoteAttachmentUrl(att.blob_id);
  return signed.url;
};

const hydrateNoteImages = async (gen: number): Promise<void> => {
  await nextTick();
  const root = noteHtmlRef.value;
  if (root === null || gen !== loadGeneration) return;
  const fetcher = props.mode === "remote" ? globalThis.fetch.bind(globalThis) : (props.api.sameOriginFetch ?? globalThis.fetch.bind(globalThis));
  const imgs = [...root.querySelectorAll<HTMLImageElement>("img[data-fav-src]")];
  await Promise.all(
    imgs.map(async (img) => {
      const src = img.getAttribute("data-fav-src");
      if (src === null || !src.startsWith("/api/v1/favorites/")) return;
      const attId = extractFavoriteAttachmentId(src);
      const matchedAtt = attId === null ? undefined : props.detail?.attachments.find((item) => item.id === attId);
      try {
        const target = await resolveNoteImageUrl(src);
        if (target === null || gen !== loadGeneration) return;
        const res = await fetcher(target);
        if (!res.ok || gen !== loadGeneration) return;
        const blob = await res.blob();
        if (gen !== loadGeneration) return;
        const url = URL.createObjectURL(blob);
        hydratedBlobUrls.push(url);
        img.src = url;
        if (matchedAtt !== undefined && matchedAtt.cache_status === "ready") {
          img.dataset.favAttId = matchedAtt.id;
          img.tabIndex = 0;
          img.setAttribute("role", "button");
          img.setAttribute("aria-label", `放大查看图片：${matchedAtt.file_name ?? (img.alt || "笔记插图")}`);
          img.title = "点击放大查看";
        }
      } catch {
        // Ignore single broken inline image without breaking the note body.
      }
    }),
  );
};

const openNoteImageFromTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLImageElement)) return false;
  const attId = target.dataset.favAttId;
  if (attId === undefined || attId === "") return false;
  attachmentsSectionRef.value?.openMediaById(attId);
  return true;
};

const onNoteHtmlClick = (event: MouseEvent): void => {
  openNoteImageFromTarget(event.target);
};

const onNoteHtmlKeydown = (event: KeyboardEvent): void => {
  if (event.key !== "Enter" && event.key !== " ") return;
  if (openNoteImageFromTarget(event.target)) {
    event.preventDefault();
  }
};

const noteAttachmentReadinessKey = computed(() =>
  (props.detail?.attachments ?? [])
    .map((att) => `${att.id}:${att.cache_status}:${att.blob_id ?? ""}`)
    .join("|"),
);

watch(
  () => [props.detail?.id ?? null, props.detail?.note_html_sanitized ?? null, noteAttachmentReadinessKey.value] as const,
  () => {
    loadGeneration += 1;
    const gen = loadGeneration;
    revokeNoteBlobs();
    if (props.detail !== null && sanitizedNoteHtml.value !== "") {
      void hydrateNoteImages(gen);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  loadGeneration += 1;
  revokeNoteBlobs();
});

const onJumpSource = (): void => {
  const jump = props.detail?.source_jump;
  if (jump === null || jump === undefined) return;
  emit("jumpSource", { conversationId: jump.conversation_id, messageId: jump.message_id });
};
</script>

<template>
  <section
    class="fav-reader-pane"
    aria-label="收藏正文"
  >
    <div class="fav-mobile-backbar">
      <AppAction
        variant="quiet"
        @click="emit('back')"
      >
        <ArrowLeft
          :size="16"
          :stroke-width="1.9"
          aria-hidden="true"
        />
        返回收藏
      </AppAction>
      <AppAction
        v-if="detail !== null"
        variant="secondary"
        :loading="exporting"
        @click="emit('exportSingle', detail.id)"
      >
        <Download
          :size="15"
          :stroke-width="1.9"
          aria-hidden="true"
        />
        导出 Markdown
      </AppAction>
    </div>

    <div
      v-if="loading && detail === null"
      class="fav-reader-empty"
      role="status"
    >
      正在加载收藏详情…
    </div>

    <div
      v-else-if="errorText !== null && detail === null"
      class="fav-reader-scroll"
    >
      <div class="fav-reader-inner">
        <AppNotice
          tone="danger"
          title="无法读取收藏详情"
        >
          {{ errorText }}
          <template #actions>
            <AppAction
              variant="secondary"
              @click="emit('retryDetail')"
            >
              重试
            </AppAction>
          </template>
        </AppNotice>
      </div>
    </div>

    <div
      v-else-if="detail === null"
      class="fav-reader-empty"
    >
      <FileText
        :size="28"
        :stroke-width="1.5"
        aria-hidden="true"
      />
      <strong>选择一条收藏即可在此阅读</strong>
      <small>
        {{
          mode === "remote"
            ? "支持查看笔记正文、公众号留存快照、合并聊天记录、语音与已同步附件。"
            : "支持查看笔记正文、公众号留存快照、合并聊天记录、语音与本地附件。"
        }}
      </small>
    </div>

    <div
      v-else
      class="fav-reader-scroll"
    >
      <div class="fav-reader-inner">
        <header class="fav-detail-head">
          <div class="fav-detail-head-top">
            <div class="fav-detail-badges">
              <span class="fav-type-pill">{{ detail.type_label }}</span>
              <span
                v-if="detail.source_deleted"
                class="fav-meta-badge is-warn"
              >微信中已删除 · 聊册已保留副本</span>
            </div>
            <div
              class="fav-detail-actions"
              :class="{ 'is-export-only': !canJumpSource }"
            >
              <AppAction
                v-if="canJumpSource"
                data-feedback-action="查看原聊天"
                variant="secondary"
                @click="onJumpSource"
              >
                查看原聊天
                <ExternalLink
                  :size="14"
                  :stroke-width="1.9"
                  aria-hidden="true"
                />
              </AppAction>
              <AppAction
                class="fav-desktop-export"
                data-feedback-action="导出收藏 Markdown"
                variant="secondary"
                :loading="exporting"
                @click="emit('exportSingle', detail.id)"
              >
                <Download
                  :size="14"
                  :stroke-width="1.9"
                  aria-hidden="true"
                />
                导出 Markdown
              </AppAction>
            </div>
          </div>

          <h2
            class="fav-detail-title"
            data-feedback-mask="message-body"
          >
            {{ detail.title }}
          </h2>

          <div class="fav-detail-sub">
            <span>{{ formatDateTimeSeparator(detail.favorited_at) }}</span>
            <span v-if="detail.source_display_name">
              来自：<span data-feedback-mask="conversation-name">{{ detail.source_display_name }}</span>
            </span>
          </div>
          <div
            v-if="(detail.tags?.length ?? 0) > 0"
            class="fav-detail-tags"
            role="group"
            aria-label="收藏标签"
          >
            <button
              v-for="tag in detail.tags"
              :key="tag"
              type="button"
              class="fav-detail-tag-btn"
              data-feedback-action="按标签筛选"
              @click="emit('selectTag', tag)"
            >
              # <span data-feedback-mask="message-preview">{{ tag }}</span>
            </button>
          </div>
        </header>

        <!-- 1. 笔记富文本（后端白名单 + 前端 DOMPurify 双重清洗） -->
        <!-- eslint-disable vue/no-v-html -->
        <article
          v-if="sanitizedNoteHtml !== ''"
          ref="noteHtmlRef"
          class="fav-rich-html"
          data-feedback-mask="message-body"
          @click="onNoteHtmlClick"
          @keydown="onNoteHtmlKeydown"
          v-html="sanitizedNoteHtml"
        />
        <!-- eslint-enable vue/no-v-html -->

        <!-- 2. 文章 / 链接卡片 + 单篇主动「留存正文」 -->
        <section
          v-if="linkPayload !== null"
          class="fav-card-box"
        >
          <div class="fav-card-kicker">
            <Globe
              :size="14"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span
              v-if="formatFavoriteHost(linkPayload.url) !== null"
              data-feedback-mask="message-body"
            >{{ formatFavoriteHost(linkPayload.url) }}</span>
            <span v-else>网页链接</span>
          </div>
          <div data-feedback-mask="message-body">
            <div class="fav-card-title">{{ linkPayload.title }}</div>
            <p
              v-if="linkPayload.desc !== '' && linkPayload.desc !== linkPayload.title"
              class="fav-card-desc"
            >
              {{ linkPayload.desc }}
            </p>
          </div>
          <div class="fav-card-actions">
            <AppAction
              v-if="isSafeExternalUrl(linkPayload.url)"
              variant="secondary"
              :href="linkPayload.url"
              target="_blank"
              rel="noopener noreferrer"
            >
              打开原链接
              <ExternalLink
                :size="14"
                :stroke-width="1.8"
                aria-hidden="true"
              />
            </AppAction>
            <AppAction
              v-if="mode !== 'remote' && detail.can_fetch_article"
              data-feedback-action="留存文章正文"
              variant="primary"
              :loading="fetchingArticle"
              @click="emit('fetchArticle', detail.id)"
            >
              {{ articleSnapshot?.status === "ready" ? "更新正文快照" : "留存正文" }}
            </AppAction>
          </div>
        </section>

        <!-- 2b. 公众号正文留存状态与离线正文 -->
        <AppNotice
          v-if="articleErrorText !== null"
          tone="danger"
          title="文章正文留存未完成"
        >
          {{ articleErrorText }}
        </AppNotice>

        <section
          v-if="articleSnapshot !== null"
          class="fav-article-snapshot"
        >
          <AppNotice
            v-if="articleSnapshot.status === 'blocked_verification'"
            tone="amber"
            title="公众号页面需要验证，未写入正文"
            :reportable="false"
          >
            原链接与摘要已完整保留；请稍后再试，或点击上方「打开原链接」在浏览器查看。
          </AppNotice>
          <AppNotice
            v-else-if="articleSnapshot.status === 'failed'"
            tone="amber"
            title="暂时未能抓取文章正文"
            :reportable="false"
          >
            <span
              v-if="articleSnapshot.failure_reason !== null"
              data-feedback-mask="message-body"
            >{{ articleSnapshot.failure_reason }}</span>
            <template v-else>原链接可能已删除或暂不可达，原始标题与链接已保留。</template>
          </AppNotice>
          <template v-else-if="sanitizedArticleHtml !== ''">
            <div class="fav-section-label">已留存的离线正文</div>
            <div
              v-if="articleSnapshot.article_title !== null || articleSnapshot.author !== null"
              class="fav-snapshot-meta"
              data-feedback-mask="message-body"
            >
              <span v-if="articleSnapshot.article_title">{{ articleSnapshot.article_title }}</span>
              <span v-if="articleSnapshot.author">作者：{{ articleSnapshot.author }}</span>
              <span>留存于 {{ formatDateTimeSeparator(articleSnapshot.fetched_at) }}</span>
            </div>
            <!-- eslint-disable vue/no-v-html -->
            <article
              class="fav-rich-html"
              data-feedback-mask="message-body"
              v-html="sanitizedArticleHtml"
            />
            <!-- eslint-enable vue/no-v-html -->
          </template>
        </section>

        <!-- 3. 合并转发聊天记录（type=14） -->
        <FavoriteRecordThread
          v-if="records.length > 0"
          :api="api"
          :account-id="accountId"
          :favorite-id="detail.id"
          :records="records"
          :attachments="detail.attachments"
          :mode="mode"
          @open-media="(id) => attachmentsSectionRef?.openMediaById(id)"
        />

        <!-- 4a. 视频号 / 视频号合集卡片（type=20/22/24/26/29/31/34） -->
        <section
          v-if="finderPayload !== null"
          class="fav-card-box fav-finder-card"
          data-feedback-mask="message-body"
        >
          <div class="fav-card-kicker">
            <Video
              :size="14"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span>{{ finderKindLabel(finderPayload.kind) }}</span>
            <span
              v-if="finderPayload.feedCount !== null && finderPayload.feedCount > 0"
              class="fav-finder-count"
            >共 {{ finderPayload.feedCount }} 个视频</span>
          </div>
          <div class="fav-card-title">{{ finderPayload.title || detail.title }}</div>
          <div
            v-if="finderPayload.author !== ''"
            class="fav-finder-meta"
          >
            视频号：{{ finderPayload.author }}
          </div>
          <p
            v-if="finderPayload.desc !== '' && finderPayload.desc !== (finderPayload.title || detail.title)"
            class="fav-card-desc"
          >
            {{ finderPayload.desc }}
          </p>
          <p class="fav-finder-hint">
            {{
              finderPayload.kind === "collection"
                ? "电脑微信不支持播放视频号合集。请在手机微信「收藏」中查看。"
                : "视频号动态与流媒体播放请在手机微信「收藏」中查看。"
            }}
          </p>
        </section>

        <!-- 4b. 位置 / 小程序 / 音频 / 商品卡片 -->
        <section
          v-if="structuredCard !== null"
          class="fav-card-box"
          data-feedback-mask="message-body"
        >
          <div class="fav-card-kicker">{{ structuredCard.kicker }}</div>
          <div class="fav-card-title">{{ structuredCard.title }}</div>
          <p
            v-if="structuredCard.body !== ''"
            class="fav-card-desc"
          >
            {{ structuredCard.body }}
          </p>
        </section>

        <!-- 4c. 不支持的收藏类型提示（对齐 PC 微信文案） -->
        <AppNotice
          v-if="unsupportedPayload !== null"
          tone="amber"
          title="不支持的收藏类型，请在手机上查看"
          :reportable="false"
        >
          <template v-if="unsupportedPayload.legacyUnrefreshed">
            该收藏未按新规则刷新（微信类型 {{ unsupportedPayload.favType }}）。请先点右上角「刷新」重试；仍不支持请在手机微信查看。
          </template>
          <template v-else>
            电脑端暂不支持解析此类收藏{{
              unsupportedPayload.favType !== null ? `（微信类型 ${unsupportedPayload.favType}）` : ""
            }}。请在手机微信「收藏」中查看。{{
              canJumpSource ? "如需回忆上下文，可点击上方「查看原聊天」。" : ""
            }}
          </template>
        </AppNotice>

        <!-- 5. 纯文本正文 -->
        <div
          v-if="showPlainText"
          class="fav-plain-body"
          data-feedback-mask="message-body"
        >
          {{ detail.content_text }}
        </div>

        <!-- 6. 媒体、语音、文件与未缓存引导 -->
        <FavoriteAttachmentsSection
          ref="attachmentsSectionRef"
          :api="api"
          :account-id="accountId"
          :favorite-id="detail.id"
          :sender-name="detail.source_display_name ?? detail.type_label"
          :favorited-at="detail.favorited_at"
          :attachments="detail.attachments"
          :inline-image-ids="inlineImageIds"
          :mode="mode"
        />
      </div>
    </div>
  </section>
</template>
