<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Minus, Square, Copy, X } from "@lucide/vue";
import { startClock } from "@/lib/clock";
import {
  DEFAULT_MACOS_TITLEBAR_INSET,
  getNativeWindowHost,
  type NativeWindowHost,
  type NativeWindowPlatform,
  type NativeWindowSnapshot,
  readNativeWindowSnapshot,
  rememberNativeWindowSnapshot,
  syncDocumentMacosChrome,
} from "@/lib/nativeWindowState";

const emit = defineEmits<{
  ready: [value: boolean];
  chromeChange: [snapshot: NativeWindowSnapshot];
}>();

const initialSnapshot = readNativeWindowSnapshot();
const available = ref(initialSnapshot.available);
const platform = ref<NativeWindowPlatform | null>(initialSnapshot.platform);
const maximized = ref(initialSnapshot.maximized);
const fullscreen = ref(initialSnapshot.fullscreen);
const titlebarInsetLeft = ref(initialSnapshot.titlebarInsetLeft);
const showsWindowsButtons = computed(() => available.value && platform.value === "windows");
const maximizeLabel = computed(() => (maximized.value ? "还原窗口" : "最大化"));
const edges = ["left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"];

let host: NativeWindowHost | undefined;
let unsubscribe: (() => void) | undefined;
let stopHandshake: (() => void) | undefined;
let attempts = 0;

const currentSnapshot = (): NativeWindowSnapshot => ({
  available: available.value,
  platform: platform.value,
  maximized: maximized.value,
  fullscreen: fullscreen.value,
  titlebarInsetLeft: titlebarInsetLeft.value,
});

const send = (action: string, edge?: string): void => {
  host?.postMessage({ type: "chat-archive-window", action, ...(edge === undefined ? {} : { edge }) });
};

const toggleMaximize = (): void => {
  if (available.value) send("toggle-maximize");
};

const startDrag = (): void => {
  if (available.value) send("start-drag");
};

const received = (value: unknown): void => {
  if (
    typeof value !== "object" ||
    value === null ||
    !("type" in value) ||
    value.type !== "chat-archive-window-state" ||
    !("maximized" in value) ||
    typeof value.maximized !== "boolean"
  ) {
    return;
  }
  const raw = value as {
    maximized: boolean;
    platform?: unknown;
    fullscreen?: unknown;
    titlebarInsetLeft?: unknown;
  };
  const resolvedPlatform: NativeWindowPlatform =
    raw.platform === "macos" || raw.platform === "windows"
      ? raw.platform
      : (host?.platform ?? "windows");
  const resolvedFullscreen = raw.fullscreen === true;
  const resolvedInset =
    resolvedPlatform === "macos"
      ? resolvedFullscreen
        ? 0
        : typeof raw.titlebarInsetLeft === "number" && Number.isFinite(raw.titlebarInsetLeft)
          ? Math.max(0, Math.round(raw.titlebarInsetLeft))
          : DEFAULT_MACOS_TITLEBAR_INSET
      : 0;
  const snapshot =
    host !== undefined
      ? rememberNativeWindowSnapshot(host, {
          platform: resolvedPlatform,
          maximized: raw.maximized,
          fullscreen: resolvedFullscreen,
          titlebarInsetLeft: resolvedInset,
        })
      : {
          available: true,
          platform: resolvedPlatform,
          maximized: raw.maximized,
          fullscreen: resolvedFullscreen,
          titlebarInsetLeft: resolvedInset,
        };
  available.value = snapshot.available;
  platform.value = snapshot.platform;
  maximized.value = snapshot.maximized;
  fullscreen.value = snapshot.fullscreen;
  titlebarInsetLeft.value = snapshot.titlebarInsetLeft;
  syncDocumentMacosChrome(snapshot);
  stopHandshake?.();
  stopHandshake = undefined;
  emit("chromeChange", snapshot);
  if (snapshot.platform === "windows") emit("ready", true);
};

onMounted(() => {
  host = getNativeWindowHost();
  if (host === undefined) return;
  unsubscribe = host.subscribe(received);
  const initial = currentSnapshot();
  if (initial.available) {
    syncDocumentMacosChrome(initial);
    emit("chromeChange", initial);
    if (initial.platform === "windows") emit("ready", true);
  }
  const handshake = (): void => {
    send("state");
    attempts++;
    if (attempts >= 20) {
      stopHandshake?.();
      stopHandshake = undefined;
    }
  };
  handshake();
  if (!available.value || platform.value === "macos") {
    stopHandshake = startClock(handshake, 250);
  }
});

onBeforeUnmount(() => {
  stopHandshake?.();
  unsubscribe?.();
});

defineExpose({ toggleMaximize, startDrag });
</script>

<template>
  <div
    v-if="showsWindowsButtons"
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
    v-if="showsWindowsButtons && !maximized"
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
