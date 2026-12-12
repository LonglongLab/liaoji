<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import MediaViewerFooter from "@/components/MediaViewerFooter.vue";
import MiddleFilename from "@/components/MiddleFilename.vue";
import { ChevronLeft, ChevronRight, Download, Image as ImageIcon, Smile, Video, X } from "@lucide/vue";
import { computed, onBeforeUnmount, reactive, ref, toRef, watch } from "vue";

import type { AttachmentSummary } from "@/api/archiveApi";
import { useModalFocus } from "@/composables/useModalFocus";
import { useSwipeBackGuard } from "@/composables/useSwipeBackGuard";
import { useZoom } from "@/composables/useZoom";
import { attachmentVariantWord } from "@/lib/attachmentStatus";
import { MEDIA_SNIFF_BYTES, mediaDownloadName, sniffMediaExtension } from "@/lib/mediaFileName";
import {
  canWriteImageToClipboard,
  computeRotateFitScale,
  copyImageBlobToClipboard,
  isImageMediaKind,
  measureImageBlobDimensions,
  mediaDisplayTitle,
  mediaSubtitle,
  type CanvasMode,
  type ImageDimensions,
  type RotationDeg,
} from "@/lib/mediaViewerHelpers";
import { hasExternalOverlay } from "@/lib/modalIsolation";
import { useWorkspace } from "@/lib/workspaceContext";
import { isWxgfAnimation, wxgfFirstFramePng } from "@/lib/wxgf/toBlob";

// 同一格数据、两端两句话：本机是「原图被配额淘汰了」，远程是「原图还没同步
// 上来，同步一次就有」（PSU-2.99 批 C / C0）。
const variantWord = attachmentVariantWord(useWorkspace());

export interface MediaViewerItem {
  attachment: AttachmentSummary;
  senderName: string;
  createdAt: number;
}

const props = withDefaults(
  defineProps<{
    open: boolean;
    items: MediaViewerItem[];
    initialIndex: number;
    scopeNotice?: string | null;
    loadAttachment: (attachmentId: string) => Promise<Blob>;
    /**
     * 打开大图的瞬间先把缩略图铺上当占位（列表通常已把它装进缓存，几乎即时），
     * 原图到达后替换——消掉「正在加载媒体……」的空屏。取不到就退回文字占位。
     */
    loadThumbnail?: ((attachmentId: string) => Promise<Blob>) | undefined;
  }>(),
  { scopeNotice: null, loadThumbnail: undefined },
);

const emit = defineEmits<{ close: [] }>();

const activeIndex = ref(props.initialIndex);
const previewUrls = reactive<Record<string, string>>({});
const placeholderUrls = reactive<Record<string, string>>({});
const imageDimensions = reactive<Record<string, ImageDimensions>>({});
const originalBlobs = new Map<string, Blob>();
const requestedThumbnails = new Set<string>();
const inFlightAttachments = new Set<string>();
const loading = ref(false);
const errorText = ref<string | null>(null);
const video = ref<HTMLVideoElement | null>(null);
const image = ref<HTMLImageElement | null>(null);
const stageEl = ref<HTMLElement | null>(null);
const stageTick = ref(0);
const playbackRate = ref(1);
const rotation = ref<RotationDeg>(0);
const canvasMode = ref<CanvasMode>("theme");
const copyState = ref<"idle" | "copied" | "error">("idle");
let copyResetTimer: ReturnType<typeof setTimeout> | null = null;
const disposed = ref(false);
const isDisposed = (): boolean => disposed.value;
let stageObserver: ResizeObserver | null = null;

const current = computed(() => props.items[activeIndex.value] ?? null);
const currentUrl = computed(() =>
  current.value === null
    ? null
    : previewUrls[current.value.attachment.id] ??
      placeholderUrls[current.value.attachment.id] ??
      null,
);
/**
 * 下载永远只挂原图字节：占位缩略图顶着「下载原文件」的名义存下来，
 * 是把 6 KB 说成了原件。原图没到之前不出下载入口。
 */
const downloadUrl = computed(() =>
  current.value === null ? null : previewUrls[current.value.attachment.id] ?? null,
);
/** 认出来的扩展名，按附件标识存；认不出就没有这个键。 */
const sniffedExtensions = reactive<Record<string, string>>({});
const downloadName = computed(() =>
  current.value === null
    ? ""
    : mediaDownloadName(
        current.value.attachment,
        current.value.createdAt,
        sniffedExtensions[current.value.attachment.id] ?? null,
      ),
);
const isImage = computed(() => isImageMediaKind(current.value?.attachment.kind));
const isVideo = computed(() => current.value?.attachment.kind === "video");
const isDarkStage = computed(() => isVideo.value || (isImage.value && canvasMode.value === "darkroom"));
const isCheckerStage = computed(() => isImage.value && canvasMode.value === "checker");
const currentImageDimensions = computed(() =>
  current.value === null ? undefined : imageDimensions[current.value.attachment.id],
);
const displayTitle = computed(() => mediaDisplayTitle(current.value));
const subtitleText = computed(() =>
  mediaSubtitle(current.value, activeIndex.value, props.items.length, currentImageDimensions.value),
);
const canCopyImage = computed(
  () => isImage.value && downloadUrl.value !== null && canWriteImageToClipboard(),
);

const recordImageDimensions = (attachmentId: string, width: number, height: number): void => {
  if (width > 0 && height > 0) imageDimensions[attachmentId] = { width, height };
};
const onImageLoad = (event: Event): void => {
  const item = current.value;
  if (item === null || !(event.target instanceof HTMLImageElement)) return;
  recordImageDimensions(item.attachment.id, event.target.naturalWidth, event.target.naturalHeight);
};

/**
 * 图片与文档预览用同一套缩放：Ctrl/⌘ + 滚轮、Ctrl/⌘ 加减号、双击切换、
 * 触摸捏合，放大后拖着看。视频没有放大的必要，所以只对图片开。
 */
const zoom = useZoom({
  isActive: () => props.open && isImage.value && currentUrl.value !== null,
  // 图片按 contain 摆放，真正画出来的画面往往比 stage 小；按框算会让人把图拖进黑边里。
  contentSize: () => {
    const element = image.value;
    if (element === null || element.naturalWidth === 0) return null;
    const ratio = Math.min(
      element.clientWidth / element.naturalWidth,
      element.clientHeight / element.naturalHeight,
    );
    return {
      width: element.naturalWidth * ratio,
      height: element.naturalHeight * ratio,
    };
  },
});

const imageTransform = computed(() => {
  if (rotation.value === 0) return zoom.transform.value;
  void stageTick.value;
  void currentImageDimensions.value;
  const fit = computeRotateFitScale(rotation.value, stageEl.value, image.value);
  const fitPart = fit < 0.999 ? ` scale(${fit.toFixed(4)})` : "";
  return `${zoom.transform.value} rotate(${String(rotation.value)}deg)${fitPart}`;
});

const rotateClockwise = (): void => {
  rotation.value = ((rotation.value + 90) % 360) as RotationDeg;
};
const resetView = (): void => {
  zoom.reset();
  rotation.value = 0;
};
const toggleCanvasMode = (target: "darkroom" | "checker"): void => {
  canvasMode.value = canvasMode.value === target ? "theme" : target;
};
const clearCopyTimer = (): void => {
  if (copyResetTimer === null) return;
  clearTimeout(copyResetTimer);
  copyResetTimer = null;
};
const copyCurrentImage = async (): Promise<void> => {
  const item = current.value;
  if (item === null || !canCopyImage.value) return;
  const targetId = item.attachment.id;
  const blob = originalBlobs.get(targetId);
  if (blob === undefined) return;
  clearCopyTimer();
  const ok = await copyImageBlobToClipboard(blob, image.value);
  if (isDisposed() || current.value?.attachment.id !== targetId) return;
  copyState.value = ok ? "copied" : "error";
  copyResetTimer = setTimeout(() => {
    copyState.value = "idle";
    copyResetTimer = null;
  }, ok ? 1800 : 2400);
};

const close = (): void => emit("close");
const openRef = toRef(props, "open");
const { container, initial, onKeydown: onModalKeydown } = useModalFocus(openRef, close);
void container;
void initial;

useSwipeBackGuard(openRef);

const clampIndex = (value: number): number =>
  props.items.length === 0 ? 0 : Math.min(Math.max(value, 0), props.items.length - 1);

const setPreviewUrl = (attachmentId: string, nextUrl: string): void => {
  const prevUrl = previewUrls[attachmentId];
  if (prevUrl !== undefined) URL.revokeObjectURL(prevUrl);
  previewUrls[attachmentId] = nextUrl;
};

const ensureThumbnail = (item: MediaViewerItem): void => {
  if (props.loadThumbnail === undefined || !isImageMediaKind(item.attachment.kind)) return;
  const attachmentId = item.attachment.id;
  if (
    previewUrls[attachmentId] !== undefined ||
    placeholderUrls[attachmentId] !== undefined ||
    requestedThumbnails.has(attachmentId)
  ) {
    return;
  }
  requestedThumbnails.add(attachmentId);
  void props
    .loadThumbnail(attachmentId)
    .then((blob) => {
      if (isDisposed()) return;
      if (previewUrls[attachmentId] === undefined && placeholderUrls[attachmentId] === undefined) {
        placeholderUrls[attachmentId] = URL.createObjectURL(blob);
      }
    })
    .catch(() => {
      requestedThumbnails.delete(attachmentId);
    });
};

const warmNeighborThumbnails = (): void => {
  if (!props.open || props.items.length <= 1 || props.loadThumbnail === undefined) return;
  const start = Math.max(0, activeIndex.value - 4);
  const end = Math.min(props.items.length - 1, activeIndex.value + 4);
  for (let index = start; index <= end; index += 1) {
    const neighbor = props.items[index];
    if (neighbor !== undefined) ensureThumbnail(neighbor);
  }
};

const thumbUrlOf = (item: MediaViewerItem): string | null =>
  placeholderUrls[item.attachment.id] ??
  (isImageMediaKind(item.attachment.kind) ? previewUrls[item.attachment.id] ?? null : null);

const loadCurrent = async (): Promise<void> => {
  const item = current.value;
  if (item === null) return;
  const attachmentId = item.attachment.id;
  if (previewUrls[attachmentId] !== undefined) {
    loading.value = false;
    errorText.value = null;
    return;
  }
  if (inFlightAttachments.has(attachmentId)) {
    loading.value = true;
    errorText.value = null;
    return;
  }
  inFlightAttachments.add(attachmentId);
  loading.value = true;
  errorText.value = null;
  ensureThumbnail(item);
  try {
    const loaded = await props.loadAttachment(attachmentId);
    if (isDisposed()) return;
    const blob = isWxgfAnimation(loaded) ? await wxgfFirstFramePng(loaded) : loaded;
    if (isDisposed()) return;
    const extension = sniffMediaExtension(new Uint8Array(await blob.slice(0, MEDIA_SNIFF_BYTES).arrayBuffer()));
    if (isDisposed()) return;
    if (extension !== null) sniffedExtensions[attachmentId] = extension;
    if (isImageMediaKind(item.attachment.kind) && imageDimensions[attachmentId] === undefined) {
      void measureImageBlobDimensions(blob).then((dims) => {
        if (!isDisposed() && dims !== null) imageDimensions[attachmentId] = dims;
      });
    }
    originalBlobs.set(attachmentId, blob);
    setPreviewUrl(attachmentId, URL.createObjectURL(blob));
  } catch {
    if (!isDisposed() && current.value?.attachment.id === attachmentId) {
      const reason = item.attachment.failure_code;
      errorText.value =
        reason === null ? "暂时无法打开媒体，请重试。" : `暂时无法打开媒体（${reason}），请重试。`;
    }
  } finally {
    inFlightAttachments.delete(attachmentId);
    if (!isDisposed() && current.value?.attachment.id === attachmentId) loading.value = false;
  }
};

const retry = async (): Promise<void> => {
  const item = current.value;
  if (item === null) return;
  const previous = previewUrls[item.attachment.id];
  if (previous !== undefined) URL.revokeObjectURL(previous);
  Reflect.deleteProperty(previewUrls, item.attachment.id);
  originalBlobs.delete(item.attachment.id);
  await loadCurrent();
};

const move = (delta: number): void => {
  const next = clampIndex(activeIndex.value + delta);
  if (next !== activeIndex.value) activeIndex.value = next;
};
const selectIndex = (index: number): void => {
  const next = clampIndex(index);
  if (next !== activeIndex.value) activeIndex.value = next;
};
const setPlaybackRate = (value: number): void => {
  playbackRate.value = value;
  if (video.value !== null) video.value.playbackRate = value;
};

let swipeFromX = 0;
let swipeFromY = 0;
let swiping = false;
const onTouchStart = (event: TouchEvent): void => {
  zoom.onTouchStart(event);
  const first = event.touches.item(0);
  swiping = event.touches.length === 1 && !zoom.pannable.value && first !== null;
  if (first !== null) {
    swipeFromX = first.clientX;
    swipeFromY = first.clientY;
  }
};
const onTouchMove = (event: TouchEvent): void => zoom.onTouchMove(event);
const onTouchEnd = (event: TouchEvent): void => {
  zoom.onTouchEnd();
  const ended = event.changedTouches.item(0);
  if (swiping && ended !== null) {
    const deltaX = ended.clientX - swipeFromX;
    if (Math.abs(deltaX) >= 50 && Math.abs(deltaX) > Math.abs(ended.clientY - swipeFromY)) {
      move(deltaX > 0 ? -1 : 1);
    }
  }
  swiping = false;
};

const onWindowKeydown = (event: KeyboardEvent): void => {
  if (!props.open || event.defaultPrevented || hasExternalOverlay()) return;
  if (event.key === "Escape") { event.preventDefault(); close(); }
  else if (event.key === "ArrowLeft") { event.preventDefault(); move(-1); }
  else if (event.key === "ArrowRight") { event.preventDefault(); move(1); }
};

const onDialogKeydown = (event: KeyboardEvent): void => {
  if (rateMenuKeys.has(event) || hasExternalOverlay()) return;
  if (event.key === "Escape") { event.preventDefault(); close(); return; }
  if (event.key === "Tab") onModalKeydown(event);
  else onWindowKeydown(event);
};

const rateMenuKeys = new WeakSet<KeyboardEvent>();
const onDialogKeydownCapture = (event: KeyboardEvent): void => {
  if (event.key !== "Escape" || hasExternalOverlay()) return;
  if (container.value?.querySelector('.media-viewer-rate [aria-expanded="true"]')) {
    rateMenuKeys.add(event);
  } else {
    event.preventDefault();
    event.stopPropagation();
    close();
  }
};

watch(
  () => [props.open, props.initialIndex, props.items.length] as const,
  ([open, initialIndex], prev) => {
    if (!open) return;
    if (prev === undefined || !prev[0]) {
      canvasMode.value = "theme";
      rotation.value = 0;
      copyState.value = "idle";
      clearCopyTimer();
    }
    activeIndex.value = clampIndex(initialIndex);
    void loadCurrent();
    warmNeighborThumbnails();
  },
  { immediate: true },
);

watch(activeIndex, () => {
  zoom.reset();
  rotation.value = 0;
  playbackRate.value = 1;
  copyState.value = "idle";
  clearCopyTimer();
  if (props.open) {
    void loadCurrent();
    warmNeighborThumbnails();
  }
});

watch(stageEl, (el) => {
  stageObserver?.disconnect();
  stageObserver = null;
  if (el !== null && typeof ResizeObserver === "function") {
    stageObserver = new ResizeObserver(() => { stageTick.value += 1; });
    stageObserver.observe(el);
  }
});

if (typeof globalThis !== "undefined") globalThis.addEventListener("keydown", onWindowKeydown);

onBeforeUnmount(() => {
  disposed.value = true;
  clearCopyTimer();
  stageObserver?.disconnect();
  stageObserver = null;
  if (typeof globalThis !== "undefined") globalThis.removeEventListener("keydown", onWindowKeydown);
  for (const url of Object.values(previewUrls)) URL.revokeObjectURL(url);
  for (const url of Object.values(placeholderUrls)) URL.revokeObjectURL(url);
  originalBlobs.clear();
  requestedThumbnails.clear();
  inFlightAttachments.clear();
});
</script>

<template>
  <div
    v-if="open"
    class="media-viewer-backdrop"
    role="dialog"
    aria-modal="true"
    aria-label="媒体查看器"
    @click.self="close"
  >
    <section
      ref="container"
      class="media-viewer"
      :class="{ 'is-dark-stage': isDarkStage }"
      @keydown.capture="onDialogKeydownCapture"
      @keydown.stop="onDialogKeydown"
    >
      <header class="media-viewer-head">
        <span
          class="media-viewer-type-icon"
          aria-hidden="true"
        >
          <Video
            v-if="isVideo"
            :size="16"
            :stroke-width="2"
          />
          <Smile
            v-else-if="current?.attachment.kind === 'emoji'"
            :size="16"
            :stroke-width="2"
          />
          <ImageIcon
            v-else
            :size="16"
            :stroke-width="2"
          />
        </span>
        <div class="media-viewer-title">
          <strong data-feedback-mask="file-name"><MiddleFilename :name="displayTitle" /></strong>
          <small
            v-if="current !== null"
            data-feedback-mask="sender-name"
          >
            {{ subtitleText }}
          </small>
        </div>
        <div class="media-viewer-head-actions">
          <a
            v-if="current !== null && downloadUrl !== null"
            data-feedback-mask="file-name"
            class="media-viewer-download"
            :href="downloadUrl"
            :download="downloadName"
          >
            <Download
              :size="15"
              :stroke-width="2"
              aria-hidden="true"
            />
            <span>{{ current.attachment.variant === "thumbnail" ? "下载当前文件" : "下载原文件" }}</span>
          </a>
          <button
            ref="initial"
            class="media-viewer-close"
            type="button"
            aria-label="关闭媒体查看器"
            @click="close"
          >
            <X
              :size="18"
              :stroke-width="2"
              aria-hidden="true"
            />
          </button>
        </div>
      </header>

      <div
        ref="stageEl"
        class="media-viewer-stage"
        :class="{
          'is-pannable': zoom.pannable.value,
          'is-dragging': zoom.dragging.value,
          'is-dark-stage': isDarkStage,
          'is-checker': isCheckerStage,
        }"
        @touchstart="onTouchStart"
        @touchmove="onTouchMove"
        @touchend="onTouchEnd"
        @touchcancel="onTouchEnd"
        @pointerdown="zoom.onPointerDown"
        @pointermove="zoom.onPointerMove"
        @pointerup="zoom.onPointerUp"
        @pointercancel="zoom.onPointerUp"
        @dblclick="zoom.toggle"
      >
        <button
          v-if="items.length > 1"
          class="media-viewer-nav is-prev"
          type="button"
          aria-label="上一页"
          :disabled="activeIndex === 0"
          @click="move(-1)"
        >
          <ChevronLeft
            :size="20"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
        <p
          v-if="loading && currentUrl === null"
          class="media-viewer-status"
          role="status"
        >
          正在加载媒体……
        </p>
        <p
          v-else-if="errorText !== null"
          class="media-viewer-status is-error"
          role="alert"
        >
          {{ errorText }}
          <AppAction
            class="text-action media-viewer-retry"
            type="button"
            @click="retry"
          >
            重试
          </AppAction>
        </p>
        <img
          v-else-if="isImage && current !== null && currentUrl !== null"
          ref="image"
          class="media-viewer-image"
          :class="{ 'is-framed': !isCheckerStage }"
          :src="currentUrl"
          :alt="current.attachment.file_name ?? '图片附件'"
          :width="currentImageDimensions?.width"
          :height="currentImageDimensions?.height"
          :style="{
            transform: imageTransform,
            transition: zoom.dragging.value ? 'none' : 'transform 0.16s ease-out',
          }"
          draggable="false"
          @load="onImageLoad"
        >
        <video
          v-else-if="current?.attachment.kind === 'video' && currentUrl !== null"
          ref="video"
          class="media-viewer-video"
          :src="`${currentUrl}#t=0.001`"
          controls
          autoplay
          playsinline
          @loadedmetadata="setPlaybackRate(playbackRate)"
        />
        <p
          v-else
          class="media-viewer-status"
        >
          当前媒体不可用。
        </p>
        <button
          v-if="items.length > 1"
          class="media-viewer-nav is-next"
          type="button"
          aria-label="下一页"
          :disabled="activeIndex === items.length - 1"
          @click="move(1)"
        >
          <ChevronRight
            :size="20"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
      </div>

      <MediaViewerFooter
        :items="items"
        :active-index="activeIndex"
        :current="current"
        :has-url="currentUrl !== null"
        :is-image="isImage"
        :is-video="isVideo"
        :is-dark-stage="isDarkStage"
        :variant-word="variantWord"
        :scope-notice="scopeNotice"
        :copy-state="copyState"
        :can-copy-image="canCopyImage"
        :canvas-mode="canvasMode"
        :rotation="rotation"
        :pannable="zoom.pannable.value"
        :zoom-label="zoom.label.value"
        :zoom-can-out="zoom.canZoomOut.value"
        :zoom-can-in="zoom.canZoomIn.value"
        :zoom-is-default="zoom.isDefault.value"
        :playback-rate="playbackRate"
        :thumb-url-of="thumbUrlOf"
        @zoom-out="zoom.zoomOut"
        @zoom-in="zoom.zoomIn"
        @reset-view="resetView"
        @rotate="rotateClockwise"
        @copy-image="copyCurrentImage"
        @toggle-canvas="toggleCanvasMode"
        @update-playback-rate="setPlaybackRate"
        @select-index="selectIndex"
      />
    </section>
  </div>
</template>
