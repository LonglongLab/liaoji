<script setup lang="ts">
import { ref } from "vue";

import type { SemanticConfigVerification, SemanticProviderMode } from "@/api/archiveApi";
import ServerManagementFields from "@/components/ServerManagementFields.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import AppAction from "@/components/ui/AppAction.vue";
import {
  formatCanaryCosine,
  isSpaceMismatchVerification,
  type SemanticFormState,
} from "@/lib/semanticSettings";

defineProps<{
  form: SemanticFormState;
  hasSavedApiKey: boolean;
  busy: boolean;
  verification: SemanticConfigVerification | null;
}>();

const emit = defineEmits<{
  "select-provider": [provider: SemanticProviderMode];
  "update-field": [field: "apiBaseUrl" | "apiModel" | "apiKey" | "modelMirrorUrl", value: string];
  test: [];
  save: [];
  close: [];
}>();

const onInput = (
  field: "apiBaseUrl" | "apiModel" | "apiKey" | "modelMirrorUrl",
  event: Event,
): void => {
  const target = event.target as HTMLInputElement | null;
  if (target !== null) emit("update-field", field, target.value);
};

const proof = ref<ServerManagementHandle | null>(null);

defineExpose({
  authorize: async (): Promise<boolean> => {
    if (proof.value === null) return true;
    return proof.value.authorize();
  },
  requireProof: (error: unknown): boolean => proof.value?.requireProof(error) ?? false,
  clear: (): void => {
    proof.value?.clear();
  },
});
</script>

<template>
  <form
    class="settings-form semantic-config-form"
    data-testid="semantic-config-form"
    @submit.prevent="emit('save')"
  >
    <div class="settings-field is-wide">
      <span>向量引擎选择</span>
      <div
        class="settings-seg"
        role="radiogroup"
        aria-label="向量引擎"
      >
        <button
          type="button"
          :aria-pressed="form.provider === 'builtin_onnx'"
          :disabled="busy"
          @click="emit('select-provider', 'builtin_onnx')"
        >
          内置离线 ONNX FP32
        </button>
        <button
          type="button"
          :aria-pressed="form.provider === 'openai_compatible_api'"
          :disabled="busy"
          @click="emit('select-provider', 'openai_compatible_api')"
        >
          外部 OpenAI 兼容 API
        </button>
      </div>
    </div>

    <template v-if="form.provider === 'openai_compatible_api'">
      <label class="settings-field is-wide">
        <span>Base URL</span>
        <input
          :value="form.apiBaseUrl"
          type="url"
          placeholder="https://example.internal/v1"
          autocomplete="off"
          :disabled="busy"
          @input="onInput('apiBaseUrl', $event)"
        >
      </label>
      <label class="settings-field">
        <span>Model</span>
        <input
          :value="form.apiModel"
          type="text"
          placeholder="BAAI/bge-base-zh-v1.5"
          autocomplete="off"
          :disabled="busy"
          @input="onInput('apiModel', $event)"
        >
      </label>
      <label class="settings-field">
        <span>API Key</span>
        <input
          :value="form.apiKey"
          type="password"
          autocomplete="new-password"
          :placeholder="hasSavedApiKey ? '已保存（不回显）；留空保持不变' : '输入 API Key'"
          :disabled="busy"
          @input="onInput('apiKey', $event)"
        >
      </label>
      <div
        class="settings-banner is-wide"
        role="note"
      >
        <div class="settings-banner-main">
          <strong>外部发送提醒</strong>
          <p>开启外部 API 后，待检索片段与查询词将发往所填端点。推荐使用局域网或专线私有服务。</p>
        </div>
      </div>
    </template>

    <template v-else>
      <label class="settings-field is-wide">
        <span>模型镜像地址（可选）</span>
        <input
          :value="form.modelMirrorUrl"
          type="url"
          placeholder="https://mirror.example.internal/bge-base-zh-v1.5"
          autocomplete="off"
          :disabled="busy"
          @input="onInput('modelMirrorUrl', $event)"
        >
      </label>
      <p class="settings-muted is-wide">
        内置模型存放于 <code>${CHAT_ARCHIVE_DATA_DIR}/models/bge-base-zh-v1.5/</code>。
      </p>
    </template>

    <div
      v-if="verification !== null && verification.reachable && !isSpaceMismatchVerification(verification)"
      class="settings-banner is-ok is-wide"
      role="status"
      data-testid="semantic-probe-ok"
    >
      <div class="settings-banner-main">
        <strong>探针校验通过</strong>
        <p>cos = {{ formatCanaryCosine(verification.canary_cosine) }} · 同向量空间，可无缝接力。</p>
      </div>
    </div>

    <div class="is-wide">
      <ServerManagementFields
        ref="proof"
        :disabled="busy"
      />
    </div>

    <div class="settings-banner-actions is-wide">
      <AppAction
        v-if="form.provider === 'openai_compatible_api'"
        type="button"
        variant="secondary"
        data-testid="semantic-test-btn"
        :disabled="busy || proof?.ready !== true"
        @click="emit('test')"
      >
        测试连接与探针
      </AppAction>
      <AppAction
        type="submit"
        variant="primary"
        data-testid="semantic-save-btn"
        :disabled="busy || proof?.ready !== true"
      >
        保存配置
      </AppAction>
      <AppAction
        type="button"
        variant="quiet"
        :disabled="busy"
        @click="emit('close')"
      >
        收起
      </AppAction>
    </div>
  </form>
</template>
