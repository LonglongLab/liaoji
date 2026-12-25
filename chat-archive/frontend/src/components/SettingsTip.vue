<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from "vue";

// 设置页的说明文字收进这里：行上只留一句话，想知道为什么再点「?」。
// 用 v-show 而不是 v-if：说明始终在 DOM 里，读屏和文本断言都拿得到。
// 真正渲染出布局后按视口坐标切到 fixed 并做边缘贴靠/上下翻转，避免被卡片圆角或窄屏边界裁切。
withDefaults(
  defineProps<{
    label?: string;
    symbol?: "?" | "i";
  }>(),
  { label: "说明", symbol: "?" },
);

const GAP = 8;
const VIEWPORT_MARGIN = 12;

const open = ref(false);
const root = ref<HTMLElement | null>(null);
const trigger = ref<HTMLButtonElement | null>(null);
const pop = ref<HTMLElement | null>(null);
const popStyle = ref<Record<string, string> | undefined>(undefined);
const popId = useId();

const positionPop = (): void => {
  const button = trigger.value;
  const panel = pop.value;
  if (!open.value || button === null || panel === null) return;
  const anchor = button.getBoundingClientRect();
  if (anchor.width === 0 && anchor.height === 0) {
    popStyle.value = undefined;
    return;
  }
  const vw = globalThis.window.innerWidth;
  const vh = globalThis.window.innerHeight;
  if (anchor.bottom < 0 || anchor.top > vh || anchor.right < 0 || anchor.left > vw) {
    open.value = false;
    return;
  }
  const popRect = panel.getBoundingClientRect();
  const popW = popRect.width > 0 ? popRect.width : Math.min(320, vw * 0.7);
  const popH = popRect.height;
  const maxLeft = Math.max(VIEWPORT_MARGIN, vw - popW - VIEWPORT_MARGIN);
  const left = Math.max(VIEWPORT_MARGIN, Math.min(anchor.left - 10, maxLeft));
  const belowTop = anchor.bottom + GAP;
  const aboveTop = anchor.top - GAP - popH;
  const maxTop = Math.max(VIEWPORT_MARGIN, vh - popH - VIEWPORT_MARGIN);
  const top =
    popH > 0 && belowTop + popH > vh - VIEWPORT_MARGIN && aboveTop >= VIEWPORT_MARGIN
      ? aboveTop
      : Math.max(VIEWPORT_MARGIN, Math.min(belowTop, maxTop));
  popStyle.value = {
    position: "fixed",
    top: `${String(Math.round(top))}px`,
    left: `${String(Math.round(left))}px`,
    zIndex: "160",
  };
};

const onPointerDown = (event: PointerEvent): void => {
  if (root.value !== null && !root.value.contains(event.target as Node)) open.value = false;
};
const onKeyDown = (event: KeyboardEvent): void => {
  if (event.key !== "Escape") return;
  event.preventDefault();
  event.stopImmediatePropagation();
  open.value = false;
  trigger.value?.focus();
};
const detach = (): void => {
  globalThis.document.removeEventListener("pointerdown", onPointerDown);
  globalThis.document.removeEventListener("keydown", onKeyDown, true);
  globalThis.window.removeEventListener("resize", positionPop);
  globalThis.window.removeEventListener("scroll", positionPop, true);
};

watch(open, (isOpen) => {
  if (isOpen) {
    globalThis.document.addEventListener("pointerdown", onPointerDown);
    globalThis.document.addEventListener("keydown", onKeyDown, true);
    globalThis.window.addEventListener("resize", positionPop);
    globalThis.window.addEventListener("scroll", positionPop, true);
    void nextTick(positionPop);
  } else {
    popStyle.value = undefined;
    detach();
  }
});
onBeforeUnmount(detach);
</script>

<template>
  <span
    ref="root"
    class="settings-tip"
  >
    <button
      ref="trigger"
      class="settings-tip-button"
      :class="{ 'is-info': symbol === 'i' }"
      type="button"
      :aria-label="label"
      :aria-expanded="open"
      :aria-controls="popId"
      @click.stop.prevent="open = !open"
    >{{ symbol }}</button>
    <span
      v-show="open"
      :id="popId"
      ref="pop"
      class="settings-tip-pop"
      :style="popStyle"
      role="note"
    >
      <slot />
    </span>
  </span>
</template>
