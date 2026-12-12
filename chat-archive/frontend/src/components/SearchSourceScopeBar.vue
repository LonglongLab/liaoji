<script setup lang="ts">
import type { SearchSourceScope } from "@/lib/favorites";

defineProps<{
  modelValue: SearchSourceScope;
}>();

const emit = defineEmits<{
  "update:modelValue": [value: SearchSourceScope];
}>();

const OPTIONS: readonly { id: SearchSourceScope; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "messages", label: "聊天记录" },
  { id: "favorites", label: "微信收藏" },
];
</script>

<template>
  <div
    class="search-source-scope"
    role="tablist"
    aria-label="搜索来源范围"
    data-testid="search-source-scope"
  >
    <button
      v-for="opt in OPTIONS"
      :key="opt.id"
      type="button"
      role="tab"
      class="search-source-pill"
      :class="{ 'is-active': modelValue === opt.id }"
      :aria-selected="modelValue === opt.id ? 'true' : 'false'"
      :data-testid="`search-scope-${opt.id}`"
      @click="emit('update:modelValue', opt.id)"
    >
      {{ opt.label }}
    </button>
  </div>
</template>

<style scoped>
.search-source-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 20px 2px;
}

.search-source-pill {
  min-height: 30px;
  padding: 4px 12px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-pill);
  background: var(--surface-pop);
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.35;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.search-source-pill:hover {
  border-color: var(--rule-strong);
  color: var(--ink);
}

.search-source-pill.is-active {
  border-color: var(--accent-solid);
  background: var(--picked-bg);
  color: var(--accent-ink);
  font-weight: 600;
}

@media (max-width: 47.99rem) {
  .search-source-scope {
    padding-inline: 14px;
  }
}
</style>
