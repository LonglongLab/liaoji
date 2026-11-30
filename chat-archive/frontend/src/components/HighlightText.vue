<script setup lang="ts">
import { computed } from "vue";

import {
  highlightDirectoryParts,
  highlightParts,
  type HighlightPart,
} from "@/lib/highlight";

const props = withDefaults(
  defineProps<{
    text: string;
    query?: string | null | undefined;
    mode?: "directory" | "literal";
  }>(),
  { query: null, mode: "directory" },
);

const parts = computed<HighlightPart[]>(() =>
  props.mode === "directory"
    ? highlightDirectoryParts(props.text, props.query)
    : highlightParts(props.text, props.query),
);
</script>

<template>
  <template
    v-for="(part, index) in parts"
    :key="index"
  ><mark
    v-if="part.matched"
    class="directory-match-mark"
  >{{ part.text }}</mark><template v-else>{{ part.text }}</template></template>
</template>
