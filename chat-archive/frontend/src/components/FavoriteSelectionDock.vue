<script setup lang="ts">
import { Download } from "@lucide/vue";

import AppAction from "@/components/ui/AppAction.vue";

defineProps<{
  selectedCount: number;
  hasVisibleItems: boolean;
  allVisibleSelected: boolean;
  exporting: boolean;
}>();

const emit = defineEmits<{
  toggleSelectAll: [];
  cancel: [];
  export: [];
}>();
</script>

<template>
  <div class="fav-selection-dock">
    <div class="fav-selection-row">
      <span class="fav-selection-count">已选 {{ selectedCount }} 条收藏</span>
      <div class="fav-selection-links">
        <AppAction
          v-if="hasVisibleItems"
          variant="quiet"
          @click="emit('toggleSelectAll')"
        >
          {{ allVisibleSelected ? "全不选" : "全选" }}
        </AppAction>
        <AppAction
          variant="quiet"
          @click="emit('cancel')"
        >
          取消
        </AppAction>
      </div>
    </div>
    <AppAction
      class="fav-selection-export"
      data-feedback-action="批量导出收藏"
      variant="primary"
      :disabled="selectedCount === 0"
      :loading="exporting"
      @click="emit('export')"
    >
      <Download
        :size="14"
        :stroke-width="1.9"
        aria-hidden="true"
      />
      导出 Markdown
    </AppAction>
  </div>
</template>
