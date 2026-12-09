<script setup lang="ts">
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    apiBaseUrl: string;
    apiModel: string;
    apiKey: string;
    hasSavedApiKey: boolean;
    apiKeyHint?: string | null | undefined;
    busy: boolean;
    idPrefix?: string | null | undefined;
    testIdPrefix?: string | null | undefined;
    baseUrlPlaceholder?: string | undefined;
    egressText?: string | undefined;
    egressSecondaryText?: string | null | undefined;
  }>(),
  {
    apiKeyHint: null,
    idPrefix: null,
    testIdPrefix: null,
    baseUrlPlaceholder: "https://example.internal/v1",
    egressText: "开启后，待检索片段与搜索词将发往所填端点。推荐使用局域网或专线私有服务。",
    egressSecondaryText: null,
  },
);

const emit = defineEmits<{
  update: [field: "apiBaseUrl" | "apiModel" | "apiKey", value: string];
}>();

const apiKeyPlaceholder = computed(() => {
  if (!props.hasSavedApiKey) return "输入 API Key（免鉴权服务可留空）";
  const hint = props.apiKeyHint?.trim();
  if (hint !== undefined && hint !== "") {
    return `已保存（${hint}），留空保持不变`;
  }
  return "已保存（不回显），留空保持不变";
});

const onInput = (field: "apiBaseUrl" | "apiModel" | "apiKey", event: Event): void => {
  const target = event.target;
  if (target instanceof HTMLInputElement) {
    emit("update", field, target.value);
  }
};
</script>

<template>
  <label class="settings-field is-wide">
    <span>接口地址（Base URL）</span>
    <input
      :id="idPrefix ? `${idPrefix}-base-url` : undefined"
      :value="apiBaseUrl"
      type="url"
      :placeholder="baseUrlPlaceholder"
      autocomplete="off"
      spellcheck="false"
      :disabled="busy"
      :data-testid="testIdPrefix ? `${testIdPrefix}-base-url` : undefined"
      @input="onInput('apiBaseUrl', $event)"
    >
  </label>
  <label class="settings-field">
    <span>模型名称（Model）</span>
    <input
      :id="idPrefix ? `${idPrefix}-model` : undefined"
      :value="apiModel"
      type="text"
      placeholder="BAAI/bge-base-zh-v1.5"
      autocomplete="off"
      spellcheck="false"
      :disabled="busy"
      :data-testid="testIdPrefix ? `${testIdPrefix}-model` : undefined"
      @input="onInput('apiModel', $event)"
    >
  </label>
  <label class="settings-field">
    <span>API 密钥（API Key，可选）</span>
    <input
      :id="idPrefix ? `${idPrefix}-api-key` : undefined"
      class="local-semantic-mono"
      :value="apiKey"
      type="password"
      autocomplete="new-password"
      spellcheck="false"
      :placeholder="apiKeyPlaceholder"
      :disabled="busy"
      :data-testid="testIdPrefix ? `${testIdPrefix}-api-key` : undefined"
      @input="onInput('apiKey', $event)"
    >
  </label>
  <div
    class="settings-banner is-wide"
    role="note"
  >
    <div class="settings-banner-main">
      <strong>外部发送提醒</strong>
      <p>{{ egressText }}</p>
      <p v-if="egressSecondaryText !== null && egressSecondaryText !== ''">
        {{ egressSecondaryText }}
      </p>
    </div>
  </div>
</template>
