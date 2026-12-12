<script setup lang="ts">
import { Tag } from "@lucide/vue";
import { computed, ref } from "vue";

const props = withDefaults(
  defineProps<{
    tagCounts: Readonly<Record<string, number>>;
    selectedTag: string | null;
    maskReason: "contact-name" | "message-preview";
    ariaLabel?: string;
    collapseThreshold?: number;
    compact?: boolean;
  }>(),
  {
    ariaLabel: "按标签筛选",
    collapseThreshold: 8,
    compact: false,
  },
);

const emit = defineEmits<{
  "update:selectedTag": [tag: string | null];
}>();

const expanded = ref(false);

const sortedEntries = computed<readonly [string, number][]>(() => {
  const list: [string, number][] = Object.entries(props.tagCounts)
    .filter(([name, count]) => name.trim() !== "" && count > 0)
    .sort((a, b) => (b[1] !== a[1] ? b[1] - a[1] : a[0].localeCompare(b[0], "zh-CN")));
  if (
    props.selectedTag !== null &&
    props.selectedTag.trim() !== "" &&
    !list.some(([name]) => name === props.selectedTag)
  ) {
    list.push([props.selectedTag, 0]);
  }
  return list;
});

const hasOverflow = computed(() => sortedEntries.value.length > props.collapseThreshold);

const visibleEntries = computed<readonly [string, number][]>(() => {
  if (!hasOverflow.value || expanded.value) return sortedEntries.value;
  const sliced = sortedEntries.value.slice(0, props.collapseThreshold);
  if (
    props.selectedTag !== null &&
    !sliced.some(([name]) => name === props.selectedTag)
  ) {
    const active = sortedEntries.value.find(([name]) => name === props.selectedTag);
    if (active !== undefined) return [...sliced, active];
  }
  return sliced;
});

const onToggleTag = (tag: string): void => {
  emit("update:selectedTag", props.selectedTag === tag ? null : tag);
};
</script>

<template>
  <div
    v-if="sortedEntries.length > 0"
    class="native-tag-strip"
    :class="{ 'is-compact': compact }"
    role="group"
    :aria-label="ariaLabel"
    data-testid="native-tag-strip"
  >
    <button
      type="button"
      class="native-tag-chip is-all"
      :class="{ 'is-active': selectedTag === null }"
      :aria-pressed="selectedTag === null ? 'true' : 'false'"
      data-feedback-action="按标签筛选"
      @click="emit('update:selectedTag', null)"
    >
      <Tag
        :size="12"
        :stroke-width="2"
        aria-hidden="true"
      />
      <span>全部标签</span>
    </button>

    <button
      v-for="[tag, count] in visibleEntries"
      :key="tag"
      type="button"
      class="native-tag-chip"
      :class="{ 'is-active': selectedTag === tag }"
      :aria-pressed="selectedTag === tag ? 'true' : 'false'"
      data-feedback-action="按标签筛选"
      @click="onToggleTag(tag)"
    >
      <span
        class="native-tag-hash"
        aria-hidden="true"
      >#</span>
      <span
        v-if="maskReason === 'contact-name'"
        class="native-tag-label"
        data-feedback-mask="contact-name"
      >{{ tag }}</span>
      <span
        v-else
        class="native-tag-label"
        data-feedback-mask="message-preview"
      >{{ tag }}</span>
      <span class="native-tag-count">{{ count }}</span>
    </button>

    <button
      v-if="hasOverflow"
      type="button"
      class="native-tag-toggle"
      :aria-expanded="expanded ? 'true' : 'false'"
      @click="expanded = !expanded"
    >
      {{ expanded ? "收起标签" : `展开全部 ${sortedEntries.length} 个标签` }}
    </button>
  </div>
</template>

<style scoped>
.native-tag-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.native-tag-strip.is-compact {
  padding: 6px 12px 8px;
  border-bottom: 1px solid var(--rule-soft);
  background: var(--surface);
}

.native-tag-chip {
  display: inline-flex;
  max-width: 100%;
  flex: none;
  align-items: center;
  gap: 3px;
  min-height: 26px;
  padding: 2px 8px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-pill, 999px);
  background: var(--surface-pop, var(--surface));
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.3;
  cursor: pointer;
  white-space: nowrap;
}

.native-tag-chip:hover {
  border-color: var(--rule-strong);
  color: var(--ink);
}

.native-tag-chip:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.native-tag-chip.is-active {
  border-color: var(--accent-solid);
  background: var(--picked-bg);
  color: var(--accent-ink);
  font-weight: 600;
}

.native-tag-hash {
  color: var(--ink-faint);
  font-weight: 500;
}

.native-tag-chip.is-active .native-tag-hash {
  color: var(--accent-ink);
}

.native-tag-label {
  overflow: hidden;
  max-width: 140px;
  text-overflow: ellipsis;
}

.native-tag-count {
  color: var(--ink-faint);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.native-tag-chip.is-active .native-tag-count {
  color: var(--accent-ink);
}

.native-tag-toggle {
  padding: 2px 6px;
  border: 0;
  border-radius: var(--radius-btn, 6px);
  background: transparent;
  color: var(--accent-ink);
  font-size: 12px;
  cursor: pointer;
}

.native-tag-toggle:hover {
  background: var(--hover-tint);
}

.native-tag-toggle:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
</style>
