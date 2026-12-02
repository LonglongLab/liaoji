<script setup lang="ts">
import { computed } from "vue";

import type { SemanticConfig, SemanticStatus } from "@/api/archiveApi";
import AppAction from "@/components/ui/AppAction.vue";
import {
  formatBytesProgress,
  formatCoveredMonth,
  type SemanticQuickAction,
} from "@/lib/semanticSettings";

const props = defineProps<{
  config: SemanticConfig | null;
  status: SemanticStatus;
  busy: boolean;
  configOpen: boolean;
}>();

const emit = defineEmits<{
  action: [kind: SemanticQuickAction];
  "open-editor": [provider?: "builtin_onnx" | "openai_compatible_api"];
  "toggle-editor": [];
  "open-mismatch": [];
}>();

const coveredMonth = computed(() => formatCoveredMonth(props.status.covered_until));
const indexedPercent = computed(() =>
  Math.max(0, Math.min(100, Math.round(props.status.indexed_ratio * 100))),
);
const downloadPercent = computed(() => {
  const total = props.status.download_total_bytes;
  const done = props.status.download_progress_bytes ?? 0;
  if (total === null || total <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
});
</script>

<template>
  <template v-if="!status.enabled || status.state === 'disabled'">
    <p class="settings-muted">
      默认关闭：0 模型下载 · 0 后台线程 · 0 额外内存。现有字面检索保持毫秒级直出。
    </p>
    <dl class="settings-facts">
      <div class="settings-fact">
        <dt>内置离线模型</dt>
        <dd>~388 MB FP32 ONNX</dd>
      </div>
      <div class="settings-fact">
        <dt>向量索引占用</dt>
        <dd>~96 MB（int8 量化）</dd>
      </div>
      <div class="settings-fact">
        <dt>空闲内存回收</dt>
        <dd>5 分钟卸载 ~500 MB</dd>
      </div>
      <div class="settings-fact">
        <dt>接力加速</dt>
        <dd>支持外部 GPU API</dd>
      </div>
    </dl>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="primary"
        data-testid="semantic-enable-builtin"
        :disabled="busy"
        @click="emit('action', 'enable')"
      >
        开启语义检索
      </AppAction>
      <AppAction
        type="button"
        variant="secondary"
        data-testid="semantic-open-api-config"
        :disabled="busy"
        @click="emit('open-editor', 'openai_compatible_api')"
      >
        配置外部 API
      </AppAction>
    </div>
  </template>

  <template v-else-if="status.state === 'model_downloading'">
    <div
      class="settings-banner"
      role="status"
    >
      <div class="settings-banner-main">
        <strong>{{ status.paused ? "模型下载已暂停" : "正在流式下载内置离线模型" }}</strong>
        <p>内置模型使用固定 SHA-256 校验，空闲 5 分钟自动卸载。</p>
      </div>
    </div>
    <span
      class="settings-meter"
      role="progressbar"
      :aria-valuenow="downloadPercent"
      aria-valuemin="0"
      aria-valuemax="100"
    >
      <i :style="{ width: `${String(downloadPercent)}%` }" />
    </span>
    <p class="settings-muted">
      {{ formatBytesProgress(status.download_progress_bytes, status.download_total_bytes) }}
    </p>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('action', status.paused ? 'resume' : 'pause')"
      >
        {{ status.paused ? "继续下载" : "暂停下载" }}
      </AppAction>
      <AppAction
        type="button"
        variant="quiet"
        :disabled="busy"
        @click="emit('action', 'disable')"
      >
        停止下载并关闭
      </AppAction>
    </div>
  </template>

  <template v-else-if="status.state === 'building'">
    <div
      class="settings-banner is-ok"
      role="status"
    >
      <div class="settings-banner-main">
        <strong>{{ status.paused ? "后台语义回填已暂停" : "正在按最新时间倒序建立索引" }}</strong>
        <p>
          <template v-if="coveredMonth !== null">
            已覆盖至 {{ coveredMonth }} ·
          </template>
          {{ status.indexed_chunks.toLocaleString("zh-CN") }}<template v-if="status.estimated_total_chunks !== null">
            / {{ status.estimated_total_chunks.toLocaleString("zh-CN") }}
          </template> 片段。字面检索与消息同步不受影响。
        </p>
      </div>
    </div>
    <span
      class="settings-meter"
      role="progressbar"
      :aria-valuenow="indexedPercent"
      aria-valuemin="0"
      aria-valuemax="100"
    >
      <i :style="{ width: `${String(indexedPercent)}%` }" />
    </span>
    <p class="settings-muted">
      覆盖率 {{ indexedPercent }}% · <code>{{ status.vector_space_id ?? "未分配" }}</code>
    </p>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('action', status.paused ? 'resume' : 'pause')"
      >
        {{ status.paused ? "继续回填" : "暂停回填" }}
      </AppAction>
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('action', 'rebuild')"
      >
        重建索引
      </AppAction>
      <AppAction
        type="button"
        variant="quiet"
        :disabled="busy"
        @click="emit('action', 'disable')"
      >
        停用
      </AppAction>
    </div>
  </template>

  <template v-else-if="status.state === 'ready'">
    <dl class="settings-facts">
      <div class="settings-fact">
        <dt>当前引擎</dt>
        <dd>{{ status.provider === "openai_compatible_api" ? (config?.api_model ?? "外部 API") : "内置 ONNX FP32" }}</dd>
      </div>
      <div class="settings-fact">
        <dt>向量空间</dt>
        <dd><code>{{ status.vector_space_id ?? "—" }}</code></dd>
      </div>
      <div class="settings-fact">
        <dt>模型内存策略</dt>
        <dd>空闲 5 分钟自动卸载</dd>
      </div>
      <div class="settings-fact">
        <dt>已建索引片段</dt>
        <dd>{{ status.indexed_chunks.toLocaleString("zh-CN") }} · {{ indexedPercent }}%</dd>
      </div>
    </dl>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('action', 'rebuild')"
      >
        重建索引
      </AppAction>
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('toggle-editor')"
      >
        {{ configOpen ? "收起配置" : "切换 / 配置外部 API" }}
      </AppAction>
      <AppAction
        type="button"
        variant="quiet"
        :disabled="busy"
        @click="emit('action', 'disable')"
      >
        停用
      </AppAction>
    </div>
  </template>

  <template v-else-if="status.state === 'space_mismatch'">
    <div
      class="settings-banner"
      role="alert"
    >
      <div class="settings-banner-main">
        <strong>向量空间不兼容：已拦截混用</strong>
        <p>已有索引空间与当前配置不兼容。字面检索与消息同步不受影响。</p>
      </div>
    </div>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="primary"
        data-testid="semantic-open-mismatch"
        @click="emit('open-mismatch')"
      >
        查看空间差异并确认重建
      </AppAction>
      <AppAction
        type="button"
        variant="secondary"
        @click="emit('open-editor')"
      >
        调整引擎配置
      </AppAction>
    </div>
  </template>

  <template v-else>
    <div
      class="settings-banner is-danger"
      role="alert"
    >
      <div class="settings-banner-main">
        <strong>语义引擎当前暂不可用</strong>
        <p>字面检索与消息同步不受影响。</p>
      </div>
    </div>
    <div class="settings-banner-actions">
      <AppAction
        type="button"
        variant="primary"
        :disabled="busy"
        @click="emit('action', 'enable')"
      >
        重试
      </AppAction>
      <AppAction
        type="button"
        variant="secondary"
        :disabled="busy"
        @click="emit('open-editor', 'openai_compatible_api')"
      >
        改用外部 API
      </AppAction>
      <AppAction
        type="button"
        variant="quiet"
        :disabled="busy"
        @click="emit('action', 'disable')"
      >
        停用
      </AppAction>
    </div>
  </template>
</template>
