<script setup lang="ts" generic="T extends string | number">
import { computed, ref } from "vue";
import Select from "primevue/select";

import HighlightText from "@/components/HighlightText.vue";
import { matchesDirectoryQuery } from "@/lib/pinyin";

export interface AppSelectOption<V extends string | number = string | number> {
  label: string;
  value: V;
  /**
   * Trimmed query string already matched by the server for this option (e.g. remark / group member).
   * Passes client filtering only while the active trimmed filter equals this exact query.
   */
  serverMatchedQuery?: string;
}

defineOptions({ inheritAttrs: false });
const props = withDefaults(defineProps<{
  options: readonly AppSelectOption<T>[];
  filter?: boolean;
  placeholder?: string;
  sensitive?: boolean;
  appendTo?: "body" | "self";
  resetFilterOnHide?: boolean;
}>(), {
  filter: true,
  placeholder: "请选择",
  sensitive: false,
  appendTo: "body",
  resetFilterOnHide: false,
});

const emit = defineEmits<{
  filter: [event: { value: string }];
  show: [];
  hide: [];
}>();

const model = defineModel<T>({ required: true });
const activeFilter = ref("");

const onFilter = (event: { value: string }): void => {
  activeFilter.value = event.value;
  emit("filter", event);
};

const onHide = (): void => {
  if (props.resetFilterOnHide) {
    activeFilter.value = "";
  }
  emit("hide");
};

const preparedOptions = computed(() => {
  const query = activeFilter.value;
  const trimmed = query.trim();
  return props.options.map((option) => ({
    ...option,
    __search:
      trimmed === "" ||
      (option.serverMatchedQuery !== undefined && option.serverMatchedQuery === trimmed) ||
      matchesDirectoryQuery(option.label, trimmed)
        ? query
        : "",
  }));
});
</script>

<template>
  <Select
    v-bind="$attrs"
    v-model="model"
    class="app-select"
    :options="preparedOptions"
    option-label="label"
    option-value="value"
    :filter="filter"
    :filter-fields="['__search']"
    :reset-filter-on-hide="resetFilterOnHide"
    filter-placeholder="搜索选项"
    :placeholder="placeholder"
    :append-to="appendTo"
    :scroll-height="'240px'"
    @filter="onFilter"
    @show="emit('show')"
    @hide="onHide"
  >
    <template #option="{ option }">
      <span
        v-if="sensitive"
        data-feedback-mask="conversation-name"
      ><HighlightText
        :text="option.label"
        :query="activeFilter"
      /></span>
      <span v-else><HighlightText
        :text="option.label"
        :query="activeFilter"
      /></span>
    </template>
  </Select>
</template>
