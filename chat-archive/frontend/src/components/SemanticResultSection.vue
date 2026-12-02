<script setup lang="ts">
import { computed } from "vue";

import type { SemanticSearchHit } from "@/api/archiveApi";
import AppAction from "@/components/ui/AppAction.vue";
import {
  buildSemanticSnippetParts,
  type SemanticUiState,
} from "@/lib/semanticSearchMerge";
import { formatTimeOfDay } from "@/utils/time";

const props = defineProps<{
  uiState: SemanticUiState;
  query: string;
  supplementHits: readonly SemanticSearchHit[];
  conversationNames: ReadonlyMap<string, string>;
  indexedRatio: number;
  coveredUntil: number | null;
  elapsedMs: number | null;
  errorMessage: string | null;
}>();

const emit = defineEmits<{
  "open-hit": [hit: SemanticSearchHit];
  retry: [];
}>();

const visible = computed(
  () => props.uiState !== "off" && props.uiState !== "all_overlap",
);

const indexedPercent = computed(() =>
  Math.max(0, Math.min(100, Math.round(props.indexedRatio * 100))),
);

const coveredMonthLabel = computed(() => {
  if (props.coveredUntil === null) return null;
  const date = new Date(props.coveredUntil * 1000);
  return `${String(date.getFullYear())}-${String(date.getMonth() + 1).padStart(2, "0")}`;
});

const elapsedLabel = computed(() => {
  if (props.elapsedMs === null) return null;
  return props.elapsedMs < 1000
    ? `${String(Math.round(props.elapsedMs))} ms`
    : `${(props.elapsedMs / 1000).toFixed(1)} s`;
});

const conversationName = (hit: SemanticSearchHit): string =>
  props.conversationNames.get(hit.conversation_id) ?? hit.conversation_id;

const tierLabel = (tier: SemanticSearchHit["relevance_tier"]): string => {
  if (tier === "high") return "高度相关";
  if (tier === "medium") return "较相关";
  return "一般相关";
};

const formatRange = (startSec: number, endSec: number): string => {
  const startDate = new Date(startSec * 1000);
  const year = String(startDate.getFullYear());
  const month = String(startDate.getMonth() + 1).padStart(2, "0");
  const day = String(startDate.getDate()).padStart(2, "0");
  return `${year}-${month}-${day} ${formatTimeOfDay(startSec)}–${formatTimeOfDay(endSec)}`;
};
</script>

<template>
  <section
    v-if="visible"
    id="semantic-results-section"
    class="semantic-section"
    :class="{ 'is-literal-zero': uiState === 'literal_zero' }"
    data-testid="semantic-result-section"
    aria-label="语义补充"
  >
    <template v-if="uiState === 'loading'">
      <div class="semantic-section-head">
        <span class="semantic-section-title">语义补充（对话片段）</span>
        <span>正在加载语义模型，上方字面结果可先查看。</span>
      </div>
      <div
        class="semantic-progress-track"
        role="status"
        aria-label="语义检索加载中"
      >
        <div class="semantic-progress-fill is-indeterminate" />
      </div>
      <div
        v-for="row in 2"
        :key="row"
        class="semantic-skeleton"
        aria-hidden="true"
      />
    </template>

    <template v-else-if="uiState === 'degraded'">
      <div class="semantic-section-head">
        <span class="semantic-section-title">语义补充（对话片段）</span>
        <span>引擎降级</span>
      </div>
      <div
        class="semantic-banner is-danger"
        role="alert"
      >
        <span>{{ errorMessage ?? "语义引擎暂不可用，当前显示字面结果。" }}</span>
        <AppAction
          type="button"
          variant="secondary"
          @click="emit('retry')"
        >
          重试
        </AppAction>
      </div>
    </template>

    <template v-else-if="uiState === 'empty'">
      <div class="semantic-section-head">
        <span class="semantic-section-title">语义补充（对话片段）</span>
        <span>覆盖率 {{ indexedPercent }}%</span>
      </div>
      <div
        class="semantic-banner is-ok"
        role="status"
      >
        <span>已检索全部已建索引片段，未找到语义相近的对话。</span>
      </div>
    </template>

    <template v-else>
      <div
        v-if="uiState === 'literal_zero'"
        class="semantic-banner is-ok"
        role="status"
        data-testid="semantic-literal-zero-banner"
      >
        <span>字面检索 0 条精确命中 · 以下为语义补充</span>
      </div>

      <div
        v-if="uiState === 'building'"
        class="semantic-banner"
        role="status"
        data-testid="semantic-building-banner"
      >
        <span>
          <template v-if="coveredMonthLabel !== null">
            语义索引构建中（已覆盖至 {{ coveredMonthLabel }} · {{ indexedPercent }}%）。
          </template>
          <template v-else>
            语义索引构建中（{{ indexedPercent }}%）。
          </template>
          更早历史片段尚未入库。
        </span>
      </div>

      <div class="semantic-section-head">
        <span class="semantic-section-title">
          语义补充（对话片段）<template v-if="elapsedLabel !== null">
            · 约 {{ elapsedLabel }}
          </template>
        </span>
        <span v-if="uiState === 'building'">已就绪片段优先展示</span>
        <span v-else>已去重</span>
      </div>

      <button
        v-for="hit in supplementHits"
        :key="hit.chunk_id"
        type="button"
        class="semantic-card"
        data-testid="semantic-hit-card"
        @click="emit('open-hit', hit)"
      >
        <div class="semantic-card-meta">
          <div class="semantic-card-meta-left">
            <span class="semantic-badge">语义相关</span>
            <span class="semantic-conv" data-feedback-mask="conversation-name">{{ conversationName(hit) }}</span>
            <span>{{ tierLabel(hit.relevance_tier) }}</span>
          </div>
          <span>{{ formatRange(hit.start_created_at, hit.end_created_at) }}</span>
        </div>
        <div class="semantic-snippet" data-feedback-mask="message-preview">
          <template
            v-for="(part, idx) in buildSemanticSnippetParts(hit)"
            :key="`${hit.chunk_id}:${String(idx)}`"
          >
            <span
              v-if="part.layer === 'muted'"
              class="semantic-snippet-muted"
            >{{ part.text }}</span>
            <span
              v-else-if="part.layer === 'overlap'"
              class="semantic-snippet-overlap"
            >{{ part.text }}</span>
            <span
              v-else
              class="semantic-snippet-core"
            >{{ part.text }}</span>
          </template>
        </div>
      </button>
    </template>
  </section>
</template>
