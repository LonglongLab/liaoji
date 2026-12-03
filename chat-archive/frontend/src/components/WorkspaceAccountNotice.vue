<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";

defineProps<{ hint: string; guide: string | null; canRetry: boolean }>();
const emit = defineEmits<{ retry: [] }>();
</script>

<template>
  <AppNotice
    tone="info"
    layout="bar"
    class="workspace-account-notice"
  >
    <p>{{ hint }}</p>
    <template
      v-if="guide !== null || canRetry"
      #actions
    >
      <AppAction
        v-if="guide !== null"
        :to="guide"
        variant="secondary"
      >
        配置账号与数据
      </AppAction>
      <AppAction
        v-if="canRetry"
        variant="quiet"
        type="button"
        @click="emit('retry')"
      >
        重新加载
      </AppAction>
    </template>
  </AppNotice>
</template>
