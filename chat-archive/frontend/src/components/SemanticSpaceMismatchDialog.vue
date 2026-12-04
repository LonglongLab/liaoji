<script setup lang="ts">
import { computed, ref, watch } from "vue";

import ServerManagementFields from "@/components/ServerManagementFields.vue";
import SettingsConfirm from "@/components/SettingsConfirm.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { formatCanaryCosine } from "@/lib/semanticSettings";

const props = withDefaults(
  defineProps<{
    open: boolean;
    busy: boolean;
    currentSpaceId: string | null;
    currentDim: number | null;
    targetSpaceId: string | null;
    targetDim: number | null;
    canaryCosine: number | null;
    errorText: string | null;
    requireServerProof?: boolean;
  }>(),
  {
    requireServerProof: true,
  },
);

const emit = defineEmits<{
  close: [];
  confirm: [];
}>();

const ack = ref(false);
const authorizing = ref(false);
const proof = ref<ServerManagementHandle | null>(null);
const effectiveBusy = computed(() => props.busy || authorizing.value);

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) {
      ack.value = false;
      authorizing.value = false;
      proof.value?.clear();
    }
  },
);

const onConfirm = async (): Promise<void> => {
  if (!ack.value || effectiveBusy.value) return;
  const manager = props.requireServerProof ? proof.value : null;
  if (manager !== null) {
    authorizing.value = true;
    let verified: boolean;
    try {
      verified = await manager.authorize();
    } finally {
      authorizing.value = false;
    }
    if (!verified) return;
  }
  emit("confirm");
};

defineExpose({
  requireProof: (error: unknown): boolean => proof.value?.requireProof(error) ?? false,
});
</script>

<template>
  <SettingsConfirm
    v-if="open"
    title="向量空间不兼容，需确认重建"
    :busy="effectiveBusy"
    @close="emit('close')"
  >
    <p>检测到目标模型与存量向量不兼容。系统已拦截静默混用。</p>
    <div class="semantic-compare-box">
      <div>
        <span>当前向量空间：</span>
        <code>{{ currentSpaceId ?? "未知" }}</code>
        <span v-if="currentDim !== null">（{{ currentDim }} 维）</span>
      </div>
      <div>
        <span>目标向量空间：</span>
        <code>{{ targetSpaceId ?? "未知" }}</code>
        <span v-if="targetDim !== null">（{{ targetDim }} 维）</span>
      </div>
      <div>
        <span>探针余弦相似度：</span>
        <code>cos = {{ formatCanaryCosine(canaryCosine) }}</code>
      </div>
    </div>
    <label class="semantic-ack-row">
      <input
        v-model="ack"
        type="checkbox"
        :disabled="effectiveBusy"
        data-testid="semantic-rebuild-ack"
      >
      <span>我已知晓：切换空间将清空存量向量并重建。原消息与字面检索不受影响。</span>
    </label>
    <ServerManagementFields
      v-if="requireServerProof"
      ref="proof"
      :disabled="effectiveBusy"
      @submit="onConfirm"
    />
    <AppNotice
      v-if="errorText !== null"
      tone="danger"
      layout="inline"
    >
      {{ errorText }}
    </AppNotice>
    <template #actions>
      <AppAction
        type="button"
        variant="secondary"
        :disabled="effectiveBusy"
        @click="emit('close')"
      >
        暂不重建
      </AppAction>
      <AppAction
        type="button"
        variant="primary"
        data-testid="semantic-confirm-rebuild"
        :disabled="effectiveBusy || !ack || (requireServerProof && proof?.ready !== true)"
        @click="onConfirm"
      >
        清空并重建语义索引
      </AppAction>
    </template>
  </SettingsConfirm>
</template>
