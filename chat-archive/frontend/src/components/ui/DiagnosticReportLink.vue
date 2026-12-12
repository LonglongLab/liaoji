<script setup lang="ts">
import { piniaSymbol } from "pinia";
import { computed, inject, ref } from "vue";
import { routerKey } from "vue-router";

import { archiveApiKey } from "@/api/injection";
import { capabilityState } from "@/lib/capabilities";
import { openDiagnosticFeedback } from "@/lib/diagnosticFeedback";
import { useCapabilityStore } from "@/stores/capabilities";

const props = withDefaults(
  defineProps<{
    /** `true` 时使用紧凑文案「反馈 ›」（适用于 `bar` 横条）；默认「排查并反馈 ›」。 */
    compact?: boolean;
    /** `true` 时不附加左侧 6px 句末留白（适用于无正文段落的独立行）。 */
    standalone?: boolean;
    /** 当前报错提示的后端稳定错误代号（可选，用于后端未记录最近故障时的前端兜底）。 */
    errorCode?: string | null;
  }>(),
  {
    compact: false,
    standalone: false,
    errorCode: null,
  },
);

const emit = defineEmits<{ opened: [] }>();
const api = inject(archiveApiKey, null);
const router = inject(routerKey, null);
const pinia = inject(piniaSymbol, null);
const capabilities = pinia !== null ? useCapabilityStore(pinia) : null;
const busy = ref(false);

const canReport = computed(() => {
  if (api === null || capabilities === null) return false;
  return (
    capabilities.deployment === "local" &&
    capabilityState(capabilities.deployment, capabilities.states, "feedback") !== "unsupported"
  );
});

const handleClick = async (): Promise<void> => {
  if (api === null || busy.value) return;
  busy.value = true;
  emit("opened");
  try {
    await openDiagnosticFeedback(api, router, {
      forceBug: true,
      ...(props.errorCode !== null ? { errorCode: props.errorCode } : {}),
    });
  } catch {
    // 反馈浮层加载或挂载失败时静默兜底，避免未捕获 Promise 拒绝。
  } finally {
    busy.value = false;
  }
};
</script>

<template>
  <button
    v-if="canReport"
    type="button"
    class="app-notice__report-link"
    :class="{ 'app-notice__report-link--standalone': standalone }"
    data-feedback-action="排查并反馈"
    :disabled="busy"
    @click="handleClick"
  >
    <template v-if="compact">反馈 ›</template>
    <template v-else>排查并反馈 ›</template>
  </button>
</template>
