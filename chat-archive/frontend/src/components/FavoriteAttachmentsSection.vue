<script setup lang="ts">
import { Download, Image as ImageIcon, Maximize2, Paperclip, Video } from "@lucide/vue";
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";

import type { ArchiveApi, AttachmentSummary, FavoriteAttachment } from "@/api/archiveApi";
import FileIcon from "@/components/FileIcon.vue";
import FilePreviewViewer from "@/components/FilePreviewViewer.vue";
import MediaViewer from "@/components/MediaViewer.vue";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import VoiceMessagePlayer from "@/components/VoiceMessagePlayer.vue";
import { toFavoriteAttachmentSummary } from "@/lib/favorites";
import { formatFileSize } from "@/lib/fileKinds";
import { downloadBlob } from "@/lib/filePreview/download";
import { remoteAttachmentLoader } from "@/lib/remoteReadModel";
import { isWxgfAnimation, wxgfFirstFramePng } from "@/lib/wxgf/toBlob";
import { apiErrorMessage } from "@/utils/errors";

interface LightboxEntry {
  attachment: AttachmentSummary;
  senderName: string;
  createdAt: number;
}

const props = withDefaults(
  defineProps<{
    api: ArchiveApi;
    accountId: string;
    favoriteId: string;
    senderName: string;
    favoritedAt: number;
    attachments: readonly FavoriteAttachment[];
    inlineImageIds?: readonly string[];
    mode?: "local" | "remote";
  }>(),
  { inlineImageIds: () => [], mode: "local" },
);

const thumbUrls = reactive<Record<string, string>>({});
const heroOriginalUrl = ref<string | null>(null);
const heroOriginalLoading = ref(false);
const mediaViewerOpen = ref(false);
const mediaViewerIndex = ref(0);
const previewAttachment = ref<AttachmentSummary | null>(null);
const previewOpen = ref(false);
const downloadError = ref<string | null>(null);

const revokeThumbs = (): void => {
  for (const [key, url] of Object.entries(thumbUrls)) {
    URL.revokeObjectURL(url);
    Reflect.deleteProperty(thumbUrls, key);
  }
  if (heroOriginalUrl.value !== null) {
    URL.revokeObjectURL(heroOriginalUrl.value);
    heroOriginalUrl.value = null;
  }
};

const mediaAttachments = computed(() =>
  props.attachments.filter(
    (att) => att.kind === "image" || att.kind === "emoji" || att.kind === "video",
  ),
);
const galleryMediaAttachments = computed(() => {
  const hidden = new Set(props.inlineImageIds);
  return mediaAttachments.value.filter((att) => !hidden.has(att.id));
});
const singleHeroMedia = computed<FavoriteAttachment | null>(() =>
  galleryMediaAttachments.value.length === 1 ? (galleryMediaAttachments.value[0] ?? null) : null,
);
const singleHeroImageSrc = computed<string | null>(() => {
  const hero = singleHeroMedia.value;
  if (hero === null || hero.kind === "video") return null;
  return heroOriginalUrl.value ?? thumbUrls[hero.id] ?? null;
});
const formatDurationLabel = (durationMs: number | null): string | null => {
  if (durationMs === null || durationMs <= 0) return null;
  const totalSec = Math.max(1, Math.round(durationMs / 1000));
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return mins > 0 ? `${String(mins)}:${String(secs).padStart(2, "0")}` : `${String(secs)} 秒`;
};
const voiceAttachments = computed(() => props.attachments.filter((att) => att.kind === "voice"));
const fileAttachments = computed(() =>
  props.attachments.filter(
    (att) => att.kind === "file" || att.kind === "html" || att.kind === "other",
  ),
);
const uncachedAttachments = computed(() =>
  props.attachments.filter((att) => att.cache_status !== "ready"),
);

const mediaViewerItems = computed<LightboxEntry[]>(() =>
  mediaAttachments.value
    .filter((att) => att.cache_status === "ready")
    .map((att) => ({
      attachment: toFavoriteAttachmentSummary(props.favoriteId, att),
      senderName: props.senderName,
      createdAt: props.favoritedAt,
    })),
);

const loadRemoteOriginal = remoteAttachmentLoader((blobId, options) =>
  props.api.getRemoteAttachmentUrl(blobId, options),
);

const loadAttachmentBlob = (
  attachmentId: string,
  variant?: "original" | "thumbnail",
  options?: { signal?: AbortSignal },
): Promise<Blob> => {
  if (props.mode === "remote") {
    const att = props.attachments.find((item) => item.id === attachmentId);
    if (att === undefined) return Promise.reject(new Error("未找到收藏附件"));
    if (variant === "thumbnail") {
      // 远端收藏缩略图已作为独立 blob 上传（fav_thumb_*），直接按原地址拉取，避免二次派生 thumbnail_blob_id。
      const thumbId = att.thumb_blob_id ?? att.blob_id;
      if (thumbId === null || thumbId === undefined) return Promise.reject(new Error("远端缩略图未就绪"));
      return loadRemoteOriginal(thumbId, options);
    }
    if (att.blob_id === null || att.blob_id === undefined) return Promise.reject(new Error("远端附件尚未同步"));
    return loadRemoteOriginal(att.blob_id, options);
  }
  if (props.api.getFavoriteAttachment === undefined) {
    return Promise.reject(new Error("附件接口不可用"));
  }
  return props.api.getFavoriteAttachment(
    props.favoriteId,
    attachmentId,
    props.accountId,
    {
      ...(variant === undefined ? {} : { variant }),
      ...(options?.signal === undefined ? {} : { signal: options.signal }),
    },
  );
};

const normalizeDisplayBlob = async (kind: FavoriteAttachment["kind"], loaded: Blob): Promise<Blob> =>
  kind !== "video" && isWxgfAnimation(loaded) ? await wxgfFirstFramePng(loaded) : loaded;

let thumbGen = 0;

const loadMediaThumbnails = async (gen: number): Promise<void> => {
  if (props.mode !== "remote" && props.api.getFavoriteAttachment === undefined) return;
  const hero = singleHeroMedia.value;
  const thumbTargets = galleryMediaAttachments.value.filter(
    (att) =>
      att.has_thumbnail ||
      (att.cache_status === "ready" && (att.kind === "image" || att.kind === "emoji")),
  );

  const thumbTask = Promise.all(
    thumbTargets.map(async (att) => {
      try {
        // 单图原件已就绪且无缩略图时直接由下方原图任务加载；原件未就绪但有缩略图时仍加载缩略图预览。
        if (hero !== null && att.id === hero.id && !att.has_thumbnail) return;
        const variant = att.has_thumbnail ? "thumbnail" : "original";
        const loaded = await loadAttachmentBlob(att.id, variant);
        const blob = await normalizeDisplayBlob(att.kind, loaded);
        if (gen !== thumbGen) return;
        thumbUrls[att.id] = URL.createObjectURL(blob);
      } catch {
        // Leave placeholder icon if thumbnail fetch fails.
      }
    }),
  );

  const heroTask = (async () => {
    if (hero === null || hero.cache_status !== "ready") {
      heroOriginalLoading.value = false;
      return;
    }
    heroOriginalLoading.value = true;
    try {
      const loaded = await loadAttachmentBlob(hero.id, "original");
      const blob = await normalizeDisplayBlob(hero.kind, loaded);
      if (gen !== thumbGen) return;
      heroOriginalUrl.value = URL.createObjectURL(blob);
    } catch {
      // Fall back to thumbnail / placeholder when original fetch fails.
    } finally {
      if (gen === thumbGen) heroOriginalLoading.value = false;
    }
  })();

  await Promise.all([thumbTask, heroTask]);
};

const attachmentReadinessKey = computed(() =>
  props.attachments
    .map((att) => `${att.id}:${att.cache_status}:${att.has_thumbnail ? "1" : "0"}:${att.blob_id ?? ""}:${att.thumb_blob_id ?? ""}`)
    .join("|"),
);

watch(
  () => props.favoriteId,
  () => {
    downloadError.value = null;
    mediaViewerOpen.value = false;
    previewOpen.value = false;
  },
);

watch(
  () => [props.favoriteId, attachmentReadinessKey.value] as const,
  () => {
    thumbGen += 1;
    const gen = thumbGen;
    revokeThumbs();
    void loadMediaThumbnails(gen);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  thumbGen += 1;
  revokeThumbs();
});

const openMediaById = (attachmentId: string): void => {
  const idx = mediaViewerItems.value.findIndex((item) => item.attachment.id === attachmentId);
  if (idx < 0) return;
  mediaViewerIndex.value = idx;
  mediaViewerOpen.value = true;
};

const openMedia = (att: FavoriteAttachment): void => {
  if (att.cache_status !== "ready") return;
  openMediaById(att.id);
};

defineExpose({ openMediaById });

const openFilePreview = (att: FavoriteAttachment): void => {
  if (att.cache_status !== "ready") return;
  previewAttachment.value = toFavoriteAttachmentSummary(props.favoriteId, att);
  previewOpen.value = true;
};

const downloadFavoriteAttachment = async (att: FavoriteAttachment): Promise<void> => {
  downloadError.value = null;
  try {
    const blob = await loadAttachmentBlob(att.id, "original");
    downloadBlob(blob, att.file_name ?? `favorite-${att.id}`);
  } catch (error) {
    downloadError.value = apiErrorMessage(error, "下载收藏附件失败，请稍后重试。");
  }
};

const onPreviewDownload = (attachmentId: string): void => {
  const att = props.attachments.find((item) => item.id === attachmentId);
  if (att !== undefined) {
    void downloadFavoriteAttachment(att);
  }
};
</script>

<template>
  <AppNotice
    v-if="downloadError !== null"
    tone="danger"
    layout="bar"
    dismissible
    @dismiss="downloadError = null"
  >
    {{ downloadError }}
  </AppNotice>

  <AppNotice
    v-if="uncachedAttachments.length > 0"
    tone="amber"
    :title="mode === 'remote' ? '部分媒体或文件尚未同步到远程归档' : '部分媒体或文件尚未在微信本地缓存'"
    :reportable="false"
  >
    {{
      mode === "remote"
        ? `有 ${String(uncachedAttachments.length)} 个附件尚未从本机同步完成；可在本机补齐后再同步。`
        : `有 ${String(uncachedAttachments.length)} 个附件尚未在微信点开下载。点开后再回到聊册点「刷新」即可补齐。`
    }}
  </AppNotice>

  <!-- 单图 / 单视频收藏：直接按原比例大图展示或内联播放，不再缩进小缩略图格 -->
  <section
    v-if="singleHeroMedia !== null"
    class="fav-media-section fav-media-hero"
  >
    <template v-if="singleHeroMedia.cache_status === 'ready'">
      <div
        v-if="singleHeroMedia.kind === 'video'"
        class="fav-hero-stage is-video"
      >
        <video
          v-if="heroOriginalUrl !== null"
          class="fav-hero-video"
          :src="`${heroOriginalUrl}#t=0.001`"
          :poster="thumbUrls[singleHeroMedia.id]"
          controls
          playsinline
          preload="metadata"
        />
        <div
          v-else
          class="fav-hero-loading"
        >
          <img
            v-if="thumbUrls[singleHeroMedia.id]"
            class="fav-hero-poster"
            :src="thumbUrls[singleHeroMedia.id]"
            alt=""
          >
          <span class="fav-hero-loading-label">
            {{ heroOriginalLoading ? "正在加载视频…" : "点击下方按钮在灯箱中查看视频" }}
          </span>
        </div>
      </div>

      <button
        v-else
        type="button"
        class="fav-hero-image-btn"
        aria-label="放大查看原图"
        @click="openMedia(singleHeroMedia)"
      >
        <img
          v-if="singleHeroImageSrc !== null"
          class="fav-hero-image"
          :src="singleHeroImageSrc"
          :alt="singleHeroMedia.file_name ?? '收藏图片'"
        >
        <span
          v-else
          class="fav-hero-loading-label"
        >正在加载原图…</span>
      </button>

      <div class="fav-hero-bar">
        <span class="fav-hero-meta">
          <span
            v-if="singleHeroMedia.file_name"
            data-feedback-mask="file-name"
          >{{ singleHeroMedia.file_name }}</span>
          <template v-else>{{ singleHeroMedia.kind === "video" ? "收藏视频" : "收藏图片" }}</template>
          <template v-if="formatDurationLabel(singleHeroMedia.duration_ms) !== null">
            · {{ formatDurationLabel(singleHeroMedia.duration_ms) }}
          </template>
          <template v-if="formatFileSize(singleHeroMedia.size) !== null">
            · {{ formatFileSize(singleHeroMedia.size) }}
          </template>
        </span>
        <div class="fav-hero-actions">
          <AppAction
            variant="secondary"
            @click="openMedia(singleHeroMedia)"
          >
            <Maximize2
              :size="14"
              :stroke-width="1.9"
              aria-hidden="true"
            />
            {{ singleHeroMedia.kind === "video" ? "灯箱播放" : "放大查看" }}
          </AppAction>
          <AppAction
            data-feedback-action="下载收藏附件"
            variant="quiet"
            @click="downloadFavoriteAttachment(singleHeroMedia)"
          >
            <Download
              :size="14"
              :stroke-width="1.9"
              aria-hidden="true"
            />
            {{ singleHeroMedia.kind === "video" ? "下载视频" : "下载原图" }}
          </AppAction>
        </div>
      </div>
    </template>

    <div
      v-else
      class="fav-hero-uncached"
      :class="{ 'has-thumb': Boolean(thumbUrls[singleHeroMedia.id]) }"
    >
      <img
        v-if="thumbUrls[singleHeroMedia.id]"
        class="fav-hero-uncached-thumb"
        :src="thumbUrls[singleHeroMedia.id]"
        :alt="singleHeroMedia.file_name ?? (singleHeroMedia.kind === 'video' ? '视频缩略图' : '图片缩略图')"
      >
      <template v-else>
        <Video
          v-if="singleHeroMedia.kind === 'video'"
          :size="24"
          :stroke-width="1.7"
          aria-hidden="true"
        />
        <ImageIcon
          v-else
          :size="24"
          :stroke-width="1.7"
          aria-hidden="true"
        />
      </template>
      <span class="fav-hero-uncached-caption">
        {{
          thumbUrls[singleHeroMedia.id]
            ? (mode === "remote"
              ? "当前仅展示缩略图，原件尚未同步到远程归档"
              : "当前仅展示缩略图，原件尚未在微信本地缓存")
            : (mode === "remote"
              ? "该媒体尚未同步到远程归档"
              : "该媒体尚未在微信本地缓存")
        }}
      </span>
    </div>
  </section>

  <!-- 多图 / 混合媒体画廊（≥2 项） -->
  <section
    v-else-if="galleryMediaAttachments.length > 1"
    class="fav-media-section"
  >
    <div class="fav-section-label">图片与视频（{{ galleryMediaAttachments.length }}）</div>
    <div class="fav-media-grid">
      <button
        v-for="att in galleryMediaAttachments"
        :key="att.id"
        type="button"
        class="fav-media-tile"
        :disabled="att.cache_status !== 'ready'"
        :aria-label="att.cache_status === 'ready' ? '查看大图或视频' : '附件尚未缓存'"
        @click="openMedia(att)"
      >
        <img
          v-if="thumbUrls[att.id]"
          :src="thumbUrls[att.id]"
          alt=""
        >
        <div
          v-else
          class="fav-media-placeholder"
        >
          <Video
            v-if="att.kind === 'video'"
            :size="22"
            :stroke-width="1.7"
            aria-hidden="true"
          />
          <ImageIcon
            v-else
            :size="22"
            :stroke-width="1.7"
            aria-hidden="true"
          />
          <span>{{ att.cache_status === "ready" ? "点击查看" : mode === "remote" ? "暂未同步" : "微信未缓存" }}</span>
        </div>
        <span
          v-if="att.cache_status !== 'ready' && thumbUrls[att.id]"
          class="fav-media-uncached-badge"
        >
          {{ mode === "remote" ? "仅缩略图" : "原件未缓存" }}
        </span>
        <span
          v-if="att.kind === 'video' && thumbUrls[att.id]"
          class="fav-media-video-badge"
          aria-hidden="true"
        >
          <Video
            :size="13"
            :stroke-width="2"
          />
          {{ formatDurationLabel(att.duration_ms) ?? "视频" }}
        </span>
      </button>
    </div>
  </section>

  <section
    v-if="voiceAttachments.length > 0"
    class="fav-voice-list"
  >
    <div class="fav-section-label">语音（{{ voiceAttachments.length }}）</div>
    <template
      v-for="att in voiceAttachments"
      :key="att.id"
    >
      <VoiceMessagePlayer
        v-if="att.cache_status === 'ready'"
        :load-audio="() => loadAttachmentBlob(att.id, 'original')"
        :label="att.file_name ?? '收藏语音'"
        :duration-ms="att.duration_ms"
      />
      <div
        v-else
        class="fav-file-card"
      >
        <span class="fav-file-meta">
          {{
            mode === "remote"
              ? "语音尚未同步到远程归档，请在本机缓存并同步后再播放。"
              : "语音尚未在电脑微信本地缓存，点开后再刷新即可播放。"
          }}
        </span>
      </div>
    </template>
  </section>

  <section
    v-if="fileAttachments.length > 0"
    class="fav-file-list"
  >
    <div class="fav-section-label">文件附件（{{ fileAttachments.length }}）</div>
    <div
      v-for="att in fileAttachments"
      :key="att.id"
      class="fav-file-card"
    >
      <div class="fav-file-info">
        <FileIcon
          v-if="att.file_name"
          :file-name="att.file_name"
        />
        <Paperclip
          v-else
          :size="18"
          :stroke-width="1.8"
          aria-hidden="true"
        />
        <div class="fav-file-copy">
          <span
            class="fav-file-name"
            data-feedback-mask="file-name"
          >{{ att.file_name ?? "未命名附件" }}</span>
          <span class="fav-file-meta">
            {{ formatFileSize(att.size) ?? "未知大小" }}
            ·
            {{ att.cache_status === "ready" ? (mode === "remote" ? "可预览" : "本地可预览") : mode === "remote" ? "暂未同步" : "微信未缓存" }}
          </span>
        </div>
      </div>
      <div
        v-if="att.cache_status === 'ready'"
        class="fav-file-actions"
      >
        <AppAction
          data-feedback-action="预览收藏文件"
          variant="secondary"
          @click="openFilePreview(att)"
        >
          预览
        </AppAction>
        <AppAction
          data-feedback-action="下载收藏附件"
          variant="quiet"
          @click="downloadFavoriteAttachment(att)"
        >
          下载
        </AppAction>
      </div>
    </div>
  </section>

  <MediaViewer
    :open="mediaViewerOpen"
    :items="mediaViewerItems"
    :initial-index="mediaViewerIndex"
    :load-attachment="(id) => loadAttachmentBlob(id, 'original')"
    :load-thumbnail="(id) => loadAttachmentBlob(id, 'thumbnail')"
    @close="mediaViewerOpen = false"
  />

  <FilePreviewViewer
    :open="previewOpen"
    :attachment="previewAttachment"
    :sender-name="senderName"
    :created-at="favoritedAt"
    :load-attachment="(id) => loadAttachmentBlob(id, 'original')"
    @close="previewOpen = false"
    @download="onPreviewDownload"
  />
</template>
