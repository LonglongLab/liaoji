<script setup lang="ts">
import AppSelect from "@/components/ui/AppSelect.vue";
import {
  Check,
  Contrast,
  Copy,
  Grid2x2,
  Image as ImageIcon,
  Minus,
  Plus,
  RotateCw,
  Video,
} from "@lucide/vue";
import { nextTick, ref, watch } from "vue";

import type { CanvasMode, MediaMetadataItem, RotationDeg } from "@/lib/mediaViewerHelpers";

const props = defineProps<{
  items: MediaMetadataItem[];
  activeIndex: number;
  current: MediaMetadataItem | null;
  hasUrl: boolean;
  isImage: boolean;
  isVideo: boolean;
  isDarkStage: boolean;
  variantWord: string;
  scopeNotice: string | null;
  copyState: "idle" | "copied" | "error";
  canCopyImage: boolean;
  canvasMode: CanvasMode;
  rotation: RotationDeg;
  pannable: boolean;
  zoomLabel: string;
  zoomCanOut: boolean;
  zoomCanIn: boolean;
  zoomIsDefault: boolean;
  playbackRate: number;
  thumbUrlOf: (item: MediaMetadataItem) => string | null;
}>();

const emit = defineEmits<{
  zoomOut: [];
  zoomIn: [];
  resetView: [];
  rotate: [];
  copyImage: [];
  toggleCanvas: [mode: "darkroom" | "checker"];
  updatePlaybackRate: [value: number];
  selectIndex: [index: number];
}>();

const thumbsEl = ref<HTMLElement | null>(null);

watch(
  () => [props.activeIndex, props.items.length] as const,
  () => {
    void nextTick(() => {
      const host = thumbsEl.value;
      if (host === null) return;
      const activeButton = host.querySelector<HTMLElement>('[aria-current="true"]');
      if (activeButton !== null && typeof activeButton.scrollIntoView === "function") {
        activeButton.scrollIntoView({ block: "nearest", inline: "center" });
      }
    });
  },
  { immediate: true },
);
</script>

<template>
  <footer
    class="media-viewer-foot"
    :class="{ 'is-dark-foot': isDarkStage, 'is-video-foot': isVideo }"
  >
    <div class="media-viewer-foot-bar">
      <div class="media-viewer-foot-copy">
        <span
          v-if="copyState === 'copied'"
          class="media-viewer-copy-note"
          role="status"
        >已复制图片到剪贴板</span>
        <span
          v-else-if="copyState === 'error'"
          class="media-viewer-copy-note is-warn"
          role="status"
        >当前环境不支持直接复制，请点击下载</span>
        <span
          v-else-if="current?.attachment.variant === 'thumbnail'"
          class="media-viewer-variant-note"
        >{{ variantWord }}</span>
        <span
          v-else-if="pannable"
          class="media-viewer-shortcut-hint"
        >拖动可平移 · 双击复原 · Esc 关闭</span>
        <span
          v-else-if="isImage && hasUrl"
          class="media-viewer-shortcut-hint"
        >Ctrl + 滚轮缩放 · 双击放大 · ← / → 切换</span>
        <span
          v-else
          class="media-viewer-shortcut-hint"
        >按 Esc 关闭 · ← / → 切换</span>
        <small v-if="scopeNotice !== null">{{ scopeNotice }}</small>
      </div>

      <!-- 和文件预览器同一套：档位阶梯、点百分比回 100%、Ctrl 滚轮/加减号 -->
      <div
        v-if="isImage && hasUrl"
        class="media-viewer-dock"
      >
        <div
          class="media-viewer-zoom"
          role="group"
          aria-label="图片缩放"
        >
          <button
            type="button"
            title="缩小（Ctrl 减号 / Ctrl + 滚轮）"
            aria-label="缩小图片"
            :disabled="!zoomCanOut"
            @click="emit('zoomOut')"
          >
            <Minus
              :size="15"
              :stroke-width="2"
              aria-hidden="true"
            />
          </button>
          <button
            type="button"
            title="恢复 100%（Ctrl 0）"
            aria-label="重置图片缩放"
            :disabled="zoomIsDefault && rotation === 0"
            @click="emit('resetView')"
          >
            {{ zoomLabel }}
          </button>
          <button
            type="button"
            title="放大（Ctrl 加号 / Ctrl + 滚轮）"
            aria-label="放大图片"
            :disabled="!zoomCanIn"
            @click="emit('zoomIn')"
          >
            <Plus
              :size="15"
              :stroke-width="2"
              aria-hidden="true"
            />
          </button>
        </div>
        <span
          class="media-viewer-dock-divider"
          aria-hidden="true"
        />
        <button
          class="media-viewer-dock-btn"
          :class="{ 'is-active': rotation !== 0 }"
          type="button"
          title="向右旋转 90°"
          aria-label="向右旋转 90°"
          @click="emit('rotate')"
        >
          <RotateCw
            :size="15"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
        <button
          v-if="canCopyImage"
          class="media-viewer-dock-btn"
          :class="{ 'is-active': copyState === 'copied' }"
          type="button"
          title="复制图片"
          aria-label="复制图片"
          @click="emit('copyImage')"
        >
          <Check
            v-if="copyState === 'copied'"
            :size="15"
            :stroke-width="2.2"
            aria-hidden="true"
          />
          <Copy
            v-else
            :size="15"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
        <button
          class="media-viewer-dock-btn"
          :class="{ 'is-active': canvasMode === 'darkroom' }"
          type="button"
          title="切换暗房背景"
          aria-label="切换暗房背景"
          :aria-pressed="canvasMode === 'darkroom'"
          @click="emit('toggleCanvas', 'darkroom')"
        >
          <Contrast
            :size="15"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
        <button
          class="media-viewer-dock-btn"
          :class="{ 'is-active': canvasMode === 'checker' }"
          type="button"
          title="透明底纹（查看透明 PNG / 表情）"
          aria-label="切换透明底纹"
          :aria-pressed="canvasMode === 'checker'"
          @click="emit('toggleCanvas', 'checker')"
        >
          <Grid2x2
            :size="15"
            :stroke-width="2"
            aria-hidden="true"
          />
        </button>
      </div>
      <div
        v-else-if="isVideo && hasUrl"
        class="media-viewer-rate"
      >
        <AppSelect
          class="media-viewer-rate-select"
          overlay-class="media-viewer-rate-panel"
          checkmark
          :model-value="playbackRate"
          :options="[0.5, 1, 1.5, 2].map(value => ({ value, label: `${String(value)}×` }))"
          aria-label="播放速度"
          :filter="false"
          @update:model-value="emit('updatePlaybackRate', $event)"
        />
      </div>
    </div>

    <nav
      v-if="items.length > 1"
      ref="thumbsEl"
      class="media-viewer-thumbs"
      aria-label="媒体缩略图切换"
    >
      <button
        v-for="(item, index) in items"
        :key="item.attachment.id"
        class="media-viewer-thumb"
        :class="{ 'is-active': index === activeIndex }"
        type="button"
        :aria-label="`查看第 ${index + 1} 项`"
        :aria-current="index === activeIndex ? 'true' : undefined"
        @click="emit('selectIndex', index)"
      >
        <img
          v-if="thumbUrlOf(item) !== null"
          :src="thumbUrlOf(item) ?? undefined"
          alt=""
          loading="lazy"
        >
        <Video
          v-else-if="item.attachment.kind === 'video'"
          :size="15"
          :stroke-width="2"
          aria-hidden="true"
        />
        <ImageIcon
          v-else
          :size="15"
          :stroke-width="2"
          aria-hidden="true"
        />
      </button>
    </nav>
  </footer>
</template>
