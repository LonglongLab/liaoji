<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";

import brandMark from "@/assets/brand/liaoji-mark.svg";
import NativeWindowControls from "@/components/NativeWindowControls.vue";
import {
  createNativeTitlebarDragController,
  EMPTY_NATIVE_WINDOW_SNAPSHOT,
  getNativeWindowHost,
  type NativeWindowSnapshot,
  readNativeWindowSnapshot,
} from "@/lib/nativeWindowState";

const supportsLocalChrome = getNativeWindowHost() !== undefined;
const windowSnapshot = ref<NativeWindowSnapshot>(
  supportsLocalChrome ? readNativeWindowSnapshot() : EMPTY_NATIVE_WINDOW_SNAPSHOT,
);
const nativeWindowReady = computed(
  () => windowSnapshot.value.available && windowSnapshot.value.platform === "windows",
);
const macosChromeReady = computed(
  () => windowSnapshot.value.available && windowSnapshot.value.platform === "macos",
);
const macosFullscreen = computed(
  () => macosChromeReady.value && windowSnapshot.value.fullscreen,
);
const titlebarDragReady = computed(() => nativeWindowReady.value || macosChromeReady.value);
const nativeControls = ref<InstanceType<typeof NativeWindowControls> | null>(null);
const titlebarDrag = createNativeTitlebarDragController({
  isReady: () => titlebarDragReady.value,
  startDrag: () => {
    nativeControls.value?.startDrag();
  },
  toggleMaximize: () => {
    nativeControls.value?.toggleMaximize();
  },
});
onBeforeUnmount(() => {
  titlebarDrag.dispose();
});
const onNativeChromeChange = (snapshot: NativeWindowSnapshot): void => {
  windowSnapshot.value = snapshot;
};
const onNativeWindowsReady = (ready: boolean): void => {
  if (ready && windowSnapshot.value.platform !== "macos") {
    windowSnapshot.value = {
      ...windowSnapshot.value,
      available: true,
      platform: "windows",
    };
  }
};
</script>

<template>
  <div
    class="boot-frame"
    role="status"
    aria-live="polite"
    aria-label="正在加载聊册"
  >
    <header
      class="boot-topbar"
      :class="{
        'has-native-controls': nativeWindowReady,
        'has-macos-chrome': macosChromeReady,
        'is-macos-fullscreen': macosFullscreen,
      }"
      :data-window-drag-region="titlebarDragReady ? 'true' : undefined"
      @mousedown="titlebarDrag.onMouseDown"
      @dblclick="titlebarDrag.onDoubleClick"
      @dragstart="titlebarDrag.onDragStart"
    >
      <div
        class="boot-brand"
        aria-hidden="true"
      >
        <img
          class="boot-brand-mark"
          :src="brandMark"
          alt=""
        >
        <span class="boot-brand-name">聊册</span>
      </div>
      <span
        class="boot-pill-skel"
        aria-hidden="true"
      />
      <div
        v-if="titlebarDragReady"
        class="boot-drag"
        aria-hidden="true"
      />
      <NativeWindowControls
        v-if="supportsLocalChrome"
        ref="nativeControls"
        @ready="onNativeWindowsReady"
        @chrome-change="onNativeChromeChange"
      />
    </header>
    <div class="boot-body">
      <div
        class="boot-rail"
        aria-hidden="true"
      >
        <span class="boot-rail-item" />
        <span class="boot-rail-item" />
        <span class="boot-rail-item" />
        <span class="boot-rail-item" />
      </div>
      <main class="boot-stage">
        <div class="boot-center">
          <div
            class="boot-badge"
            aria-hidden="true"
          >
            <img
              :src="brandMark"
              alt=""
            >
          </div>
          <p class="boot-title">
            聊册
          </p>
          <p class="boot-sub">
            正在加载…
          </p>
          <div
            class="boot-bar"
            aria-hidden="true"
          >
            <div class="boot-bar-fill" />
          </div>
        </div>
      </main>
    </div>
  </div>
</template>
