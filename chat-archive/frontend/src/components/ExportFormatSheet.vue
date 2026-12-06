<script setup lang="ts">
import { computed, ref, useId } from "vue";
import ButtonProgress from "@/components/ui/ButtonProgress.vue";

import type { BundleKind, BundlePlan } from "@/lib/exportDocument/bundle";
import type { ExportFormat } from "@/lib/exportDocument/format";
import { formatBytes } from "@/utils/format";

/**
 * 选导出成什么（PSU-2.169；PSU-2.179 起「HTML」换成「网页（压缩包）」）。
 *
 * 压缩包那一项会先把**按类的个数与大小**说在前面（原型 `zip-export.html` 第 5 块）：
 * 附件动辄几十 MB，点下去之前就该知道。大小是估的——原图与文件用归档里记的字节数，
 * 缩略图与 mp3 按经验值——所以一律写「约」；有不知道大小的就写「至少」。
 * 长图那一项仍然不报大小：它要渲染完才知道，报一个不敢担保的数不如不报。
 */
const props = defineProps<{
  count: number;
  /** 这批里能带上的图片张数。 */
  imageCount: number;
  conversationName: string;
  format: ExportFormat;
  useOriginals: boolean;
  /** 压缩包的清单；格式不是压缩包时不用。 */
  plan: BundlePlan | null;
  includeVideos: boolean;
  /** 本机语音转成 mp3；远端原样是 wav（PSU-2.178 的 profile 差异）。 */
  voiceAsMp3: boolean;
  /** 导出过程中的那句进度，比如「正在取附件 3/9」。 */
  progress: string | null;
  busy: boolean;
  error?: string | null;
}>();

const emit = defineEmits<{
  "update:format": [format: ExportFormat];
  "update:use-originals": [value: boolean];
  "update:include-videos": [value: boolean];
  confirm: [];
  close: [];
}>();

/** 超过这么大加一句黄色提醒，但不拦（用户在原型上没有反对这条）。 */
const LARGE_BUNDLE_BYTES = 200 * 1024 * 1024;

const formatGroupRef = ref<HTMLElement | null>(null);
const bundleDescId = useId();
const markdownDescId = useId();
const imageDescId = useId();
const FORMAT_ORDER: readonly ExportFormat[] = ["bundle", "markdown", "image"];
const needsBundlePlan = computed(
  () => props.format === "bundle" || props.format === "markdown",
);

const onFormatKeydown = (event: KeyboardEvent, current: ExportFormat): void => {
  if (props.busy) return;
  if (!["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
  event.preventDefault();
  const delta = event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 1;
  const nextIndex =
    (FORMAT_ORDER.indexOf(current) + delta + FORMAT_ORDER.length) % FORMAT_ORDER.length;
  const next = FORMAT_ORDER[nextIndex];
  if (next === undefined) return;
  emit("update:format", next);
  formatGroupRef.value?.querySelectorAll<HTMLButtonElement>(".export-format")[nextIndex]?.focus();
};

const originalsNote = computed(() =>
  props.imageCount === 0
    ? "这批里没有图片"
    : `这批里有 ${String(props.imageCount)} 张图`,
);

const confirmLabel = computed(() => {
  if (props.format === "image") return "存为图片";
  if (props.format === "bundle") return "导出压缩包";
  return props.plan === null || props.plan.entries.length === 0
    ? "导出 Markdown"
    : "导出 Markdown 压缩包";
});

interface ContentRow {
  kind: BundleKind;
  label: string;
  size: string;
}

const UNIT: Record<BundleKind, [string, string]> = {
  image: ["张", "图片"],
  audio: ["条", "语音"],
  video: ["段", "视频"],
  file: ["个", "文件"],
};

const rows = computed<ContentRow[]>(() => {
  const plan = props.plan;
  if (plan === null) return [];
  return (["image", "audio", "video", "file"] as const)
    .filter((kind) => plan.counts[kind] > 0)
    .map((kind) => {
      const [unit, word] = UNIT[kind];
      const suffix = kind === "audio" && props.voiceAsMp3 ? "（转成 mp3）" : "";
      const size =
        kind === "video" && !props.includeVideos
          ? (props.format === "markdown" ? "不包含" : "只留封面")
          : sizeWords(plan.bytes[kind], plan.unknownByKind[kind], plan.included[kind]);
      return { kind, label: `${word} ${String(plan.counts[kind])} ${unit}${suffix}`, size };
    });
});

/**
 * 一类的大小怎么说：全都知道＝「约 X」；有几条不知道＝「至少 X」；
 * 一条都不知道＝「大小未知」（远端的文件常常如此）——绝不写成「约 0 B」。
 */
const sizeWords = (bytes: number, unknown: number, included: number): string => {
  if (included === 0) return "都拿不到了";
  if (unknown >= included) return "大小未知";
  return unknown > 0 ? `至少 ${formatBytes(bytes)}` : `约 ${formatBytes(bytes)}`;
};

const totalLabel = computed(() => {
  const plan = props.plan;
  if (plan === null) return "";
  const size = formatBytes(plan.totalBytes);
  return plan.unknownSizes > 0 ? `至少 ${size}` : `约 ${size}`;
});

const unavailableNote = computed(() => {
  const plan = props.plan;
  if (plan === null) return null;
  const parts = (["image", "audio", "video", "file"] as const)
    .filter((kind) => plan.unavailable[kind] > 0)
    .map((kind) => `${String(plan.unavailable[kind])} ${UNIT[kind][0]}${UNIT[kind][1]}`);
  return parts.length === 0
    ? null
    : props.format === "markdown"
      ? `${parts.join("、")}本机和微信里都已经没有了，Markdown 里会标成「未能获取」。`
      : `${parts.join("、")}本机和微信里都已经没有了，网页里会标成「没能带上」。`;
});
</script>

<template>
  <section
    class="export-sheet"
    role="region"
    aria-label="选择导出格式"
  >
    <header class="export-sheet-head">
      <strong>导出 {{ count }} 条</strong>
      <span data-feedback-mask="conversation-name">{{ conversationName }}</span>
      <button
        type="button"
        class="export-sheet-close"
        aria-label="取消导出"
        :disabled="busy"
        @click="emit('close')"
      >
        ✕
      </button>
    </header>

    <div
      ref="formatGroupRef"
      class="export-sheet-formats"
      role="group"
      aria-label="导出格式"
    >
      <div
        class="export-format-card"
        :class="{ 'is-on': format === 'bundle', 'is-disabled': busy }"
      >
        <button
          type="button"
          class="export-format"
          :disabled="busy"
          :class="{ 'is-on': format === 'bundle' }"
          :aria-pressed="format === 'bundle'"
          :aria-describedby="bundleDescId"
          @click="emit('update:format', 'bundle')"
          @keydown="onFormatKeydown($event, 'bundle')"
        >
          <span class="export-format-name">网页（压缩包）</span>
        </button>
        <small
          :id="bundleDescId"
          class="export-format-desc"
        >解压后双击网页就能看。图片能放大，语音、视频能播，文件能打开，断网也行</small>
      </div>
      <div
        class="export-format-card"
        :class="{ 'is-on': format === 'markdown', 'is-disabled': busy }"
      >
        <button
          type="button"
          class="export-format"
          :disabled="busy"
          :class="{ 'is-on': format === 'markdown' }"
          :aria-pressed="format === 'markdown'"
          :aria-describedby="markdownDescId"
          @click="emit('update:format', 'markdown')"
          @keydown="onFormatKeydown($event, 'markdown')"
        >
          <span class="export-format-name">Markdown（适配 AI / Obsidian）</span>
        </button>
        <small
          :id="markdownDescId"
          class="export-format-desc"
        >适合发给 AI 或存进 Obsidian</small>
      </div>
      <div
        class="export-format-card"
        :class="{ 'is-on': format === 'image', 'is-disabled': busy }"
      >
        <button
          type="button"
          class="export-format"
          :disabled="busy"
          :class="{ 'is-on': format === 'image' }"
          :aria-pressed="format === 'image'"
          :aria-describedby="imageDescId"
          @click="emit('update:format', 'image')"
          @keydown="onFormatKeydown($event, 'image')"
        >
          <span class="export-format-name">图片（长图）</span>
        </button>
        <small
          :id="imageDescId"
          class="export-format-desc"
        >
          发给人看；太长的话会按消息之间的空隙切成多张，打包成一个 zip。
          嵌套的聊天记录就地展开，语音、视频只留样子
        </small>
      </div>
    </div>

    <div
      v-if="needsBundlePlan && plan !== null && rows.length > 0"
      class="export-contents"
      aria-label="压缩包里会有什么"
    >
      <div
        v-for="row in rows"
        :key="row.kind"
        class="export-contents-row"
      >
        <span class="export-contents-label">{{ row.label }}</span>
        <span class="export-contents-size">{{ row.size }}</span>
        <button
          v-if="row.kind === 'video'"
          type="button"
          role="switch"
          class="export-switch"
          :class="{ 'is-on': includeVideos }"
          :aria-checked="includeVideos"
          :disabled="busy"
          aria-label="带上视频"
          @click="emit('update:include-videos', !includeVideos)"
        />
      </div>
      <div class="export-contents-row is-total">
        <span class="export-contents-label">预计大小</span>
        <span class="export-contents-size">{{ totalLabel }}</span>
      </div>
    </div>

    <div class="export-sheet-toggle">
      <span class="export-sheet-toggle-label">
        用原图
        <small>{{ originalsNote }}</small>
      </span>
      <button
        type="button"
        role="switch"
        class="export-switch"
        :class="{ 'is-on': useOriginals }"
        :aria-checked="useOriginals"
        :disabled="busy || imageCount === 0"
        aria-label="用原图"
        @click="emit('update:use-originals', !useOriginals)"
      />
    </div>
    <p
      v-if="imageCount > 0"
      class="export-sheet-note"
    >
      缺省用微信自带的缩略图，够看也够发。勾了原图就原样带上原图，文件会明显变大。
    </p>

    <template v-if="needsBundlePlan && plan !== null">
      <p
        v-if="plan.refetchCount > 0"
        class="export-sheet-warn"
      >
        有 {{ plan.refetchCount }} 个附件本机已经清掉了。导出时会先去微信的文件里重新取，要多花一点时间。
      </p>
      <p
        v-if="unavailableNote !== null"
        class="export-sheet-warn"
      >
        {{ unavailableNote }}
      </p>
      <p
        v-if="plan.totalBytes > LARGE_BUNDLE_BYTES"
        class="export-sheet-warn"
      >
        压缩包比较大（{{ totalLabel }}），打包要一会儿；不需要视频的话可以把「视频」关掉。
      </p>
    </template>

    <p
      v-if="error"
      class="export-sheet-error"
      role="alert"
    >
      {{ error }}
    </p>
    <button
      type="button"
      class="export-sheet-go"
      :disabled="busy"
      :aria-busy="busy"
      :aria-label="busy ? (progress ?? '正在生成导出') : undefined"
      @click="emit('confirm')"
    >
      <ButtonProgress :busy="busy">
        {{ confirmLabel }}
      </ButtonProgress>
    </button>
  </section>
</template>

<style scoped>
/* 与分享面板同一个取法：底色贴满，内容收在中间 560px 一列。 */
.export-sheet {
  padding: 14px max(14px, calc((100% - 560px) / 2)) 16px;
  border-top: 1px solid var(--rule-soft);
  background: var(--surface);
}

.export-sheet-head {
  position: relative;
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
  padding-right: 44px;
}

.export-sheet-head strong {
  flex-shrink: 0;
  font-size: 15px;
}

.export-sheet-head span {
  min-width: 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.export-sheet-close {
  position: absolute;
  top: -2px;
  right: 0;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  border-radius: var(--radius-btn);
  background: none;
  color: var(--ink-faint);
  font: inherit;
  cursor: pointer;
}

.export-sheet-error {
  margin: 10px 0;
  color: var(--danger);
  font-size: 13px;
}

.export-sheet-formats {
  display: grid;
  gap: 8px;
}

.export-format-card {
  position: relative;
  padding: 10px 12px;
  border: 1.5px solid var(--rule-soft);
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
  color: var(--ink);
}

.export-format-card.is-on {
  border-color: var(--accent-solid);
  background: var(--safe-bg);
}

.export-format-card.is-disabled {
  opacity: 0.6;
}

.export-format {
  display: block;
  width: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--radius-btn);
  background: transparent;
  color: var(--ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.export-format::after {
  position: absolute;
  inset: 0;
  border-radius: var(--radius-btn);
  content: "";
}

.export-format:focus-visible {
  outline: none;
  color: var(--accent-ink);
}

.export-format:focus-visible::after {
  background: var(--focus-glow);
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.export-format-name {
  display: block;
  font-size: 14px;
  font-weight: 600;
}

.export-format-desc {
  display: block;
  margin-top: 2px;
  color: var(--ink-soft);
}

.export-sheet-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 10px;
  padding: 9px 12px;
  border: 1px solid var(--rule-soft);
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
}

.export-sheet-toggle-label {
  font-size: 13.5px;
}

.export-sheet-toggle-label small {
  display: block;
  color: var(--ink-soft);
}

.export-switch {
  position: relative;
  width: 44px;
  height: 44px;
  flex: none;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  background: transparent;
  cursor: pointer;
}

.export-switch::before {
  position: absolute;
  top: 9px;
  right: 1px;
  left: 1px;
  height: 24px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-pill);
  background: var(--track);
  content: "";
  transition: background-color 0.15s, border-color 0.15s;
}

.export-switch::after {
  position: absolute;
  top: 12px;
  left: 4px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--on-accent);
  box-shadow: var(--shadow-sm);
  content: "";
  transition: transform 0.15s;
}

.export-switch.is-on::before {
  border-color: var(--accent-solid);
  background: var(--accent-solid);
}

.export-switch.is-on::after {
  transform: translateX(18px);
}

.export-switch:disabled {
  cursor: not-allowed;
  opacity: 0.42;
}

.export-switch:disabled::before {
  border-style: dashed;
  background: var(--surface-sunken);
}

.export-sheet-note {
  margin: 8px 0 0;
  color: var(--ink-faint);
  font-size: 12.5px;
}

.export-sheet-go {
  width: 100%;
  margin-top: 12px;
  padding: 12px;
  border: 0;
  border-radius: var(--radius-btn);
  background: var(--accent-solid);
  color: var(--on-accent);
  font: inherit;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
}

.export-sheet-go:disabled {
  cursor: progress;
  opacity: 0.6;
}

.export-contents {
  margin-top: 10px;
  border: 1px solid var(--rule-soft);
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
}

.export-contents-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 12px;
  border-top: 1px solid var(--rule-soft);
  font-size: 13px;
}

.export-contents-row:first-child {
  border-top: 0;
}

.export-contents-label {
  flex: 1;
  color: var(--ink);
}

.export-contents-size {
  color: var(--ink-soft);
  white-space: nowrap;
}

.export-contents-row.is-total {
  background: var(--surface-sunken);
  font-weight: 600;
}

.export-contents-row.is-total .export-contents-size {
  color: var(--ink);
}

.export-sheet-warn {
  margin: 8px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--warn-border);
  border-radius: var(--radius-btn);
  background: var(--warn-bg);
  color: var(--warn);
  font-size: 12.5px;
}

@media (max-width: 47.99rem) {
  .export-sheet {
    padding: 12px 14px 16px;
  }

  .export-sheet-formats {
    gap: 6px;
  }

  .export-format-card {
    padding: 8px 10px;
  }

  .export-contents {
    margin-top: 8px;
  }

  .export-contents-row {
    padding: 6px 10px;
  }

  .export-sheet-toggle {
    margin-top: 8px;
    padding: 7px 10px;
  }

  .export-sheet-go {
    margin-top: 10px;
    padding: 11px;
  }
}
</style>
