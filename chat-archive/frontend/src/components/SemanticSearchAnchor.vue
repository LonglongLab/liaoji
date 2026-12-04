<script setup lang="ts">
import type { semanticAnchorMeta } from "@/lib/semanticSearchMerge";

defineProps<{ meta: ReturnType<typeof semanticAnchorMeta> }>();
defineEmits<{ jump: [] }>();
</script>

<template>
  <div v-if="meta.visible" class="semantic-anchor-bar">
    <button
      v-if="meta.interactive"
      type="button"
      class="semantic-anchor-pill"
      data-testid="semantic-anchor-pill"
      aria-label="跳转到语义补充结果"
      @click="$emit('jump')"
    >
      <span>{{ meta.text }}</span>
    </button>
    <div v-else role="status" class="semantic-anchor-pill is-static" data-testid="semantic-anchor-pill">
      <span>{{ meta.text }}</span>
    </div>
  </div>
</template>
