<script setup lang="ts">
import { ref } from "vue";

import brandMark from "@/assets/brand/liaoji-mark.svg";
import NativeWindowControls from "@/components/NativeWindowControls.vue";
import { getNativeWebView, readNativeWindowSnapshot } from "@/lib/nativeWindowState";

const supportsLocalChrome = getNativeWebView() !== undefined;
const nativeWindowReady = ref(supportsLocalChrome && readNativeWindowSnapshot().available);
const nativeControls = ref<InstanceType<typeof NativeWindowControls> | null>(null);
</script>

<template>
  <div
    class="boot-frame"
    role="status"
    aria-live="polite"
    aria-label="正在加载聊记"
  >
    <header
      class="boot-topbar"
      :class="{ 'has-native-controls': nativeWindowReady }"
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
        <span class="boot-brand-name">聊记</span>
      </div>
      <span
        class="boot-pill-skel"
        aria-hidden="true"
      />
      <div
        v-if="nativeWindowReady"
        class="boot-drag pywebview-drag-region"
        aria-hidden="true"
        @dblclick="nativeControls?.toggleMaximize()"
      />
      <NativeWindowControls
        v-if="supportsLocalChrome"
        ref="nativeControls"
        @ready="nativeWindowReady = $event"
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
            聊记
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
