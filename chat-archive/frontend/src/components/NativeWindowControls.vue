<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Minus, Square, Copy, X } from "@lucide/vue";
import { startClock } from "@/lib/clock";
import {
  getNativeWebView,
  type NativeMessages,
  readNativeWindowSnapshot,
  rememberNativeWindowSnapshot,
} from "@/lib/nativeWindowState";

const emit = defineEmits<{ ready: [value: boolean] }>();
const initialSnapshot = readNativeWindowSnapshot();
const available = ref(initialSnapshot.available);
const maximized = ref(initialSnapshot.maximized);
const maximizeLabel = computed(() => maximized.value ? "还原窗口" : "最大化");
const edges = ["left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"];
let native: NativeMessages | undefined;
let stopHandshake: (() => void) | undefined;
let attempts = 0;
const send = (action: string, edge?: string): void => {
  native?.postMessage({ type: "chat-archive-window", action, ...(edge === undefined ? {} : { edge }) });
};
const toggleMaximize = (): void => { if (available.value) send("toggle-maximize"); };
const received = (event: MessageEvent<unknown>): void => {
  const value = event.data;
  if (typeof value !== "object" || value === null || !("type" in value) || value.type !== "chat-archive-window-state"
    || !("maximized" in value) || typeof value.maximized !== "boolean") return;
  if (native !== undefined) rememberNativeWindowSnapshot(native, value.maximized);
  available.value = true; maximized.value = value.maximized;
  stopHandshake?.(); stopHandshake = undefined; emit("ready", true);
};
onMounted(() => {
  native = getNativeWebView();
  if (native === undefined) return;
  native.addEventListener("message", received);
  if (available.value) emit("ready", true);
  const handshake = (): void => {
    send("state"); attempts++;
    if (attempts >= 20) { stopHandshake?.(); stopHandshake = undefined; }
  };
  handshake();
  if (!available.value) stopHandshake = startClock(handshake, 250);
});
onBeforeUnmount(() => { stopHandshake?.(); native?.removeEventListener("message", received); });
defineExpose({ toggleMaximize });
</script>

<template>
  <div
    v-if="available"
    class="native-window-controls"
    role="group"
    aria-label="窗口控制"
  >
    <button
      type="button"
      aria-label="最小化"
      title="最小化"
      @click="send('minimize')"
    >
      <Minus
        :size="16"
        aria-hidden="true"
      />
    </button>
    <button
      type="button"
      :aria-label="maximizeLabel"
      :title="maximizeLabel"
      @click="toggleMaximize"
    >
      <component
        :is="maximized ? Copy : Square"
        :size="14"
        aria-hidden="true"
      />
    </button>
    <button
      type="button"
      class="native-window-close"
      aria-label="关闭窗口"
      title="关闭窗口"
      @click="send('close')"
    >
      <X
        :size="18"
        aria-hidden="true"
      />
    </button>
  </div>
  <Teleport
    v-if="available && !maximized"
    to="body"
  >
    <div
      v-for="edge in edges"
      :key="edge"
      class="native-resize-edge"
      :class="`native-resize-${edge}`"
      aria-hidden="true"
      @pointerdown.left.prevent="send('resize', edge)"
    />
  </Teleport>
</template>
