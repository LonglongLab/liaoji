<script setup lang="ts">
import { X } from "@lucide/vue";
import { ref } from "vue";

import UpdateSettingsPanel from "@/components/UpdateSettingsPanel.vue";
import { useModalFocus } from "@/composables/useModalFocus";

// PSU-2.335：引导页应用更新弹窗，仅本机桌面端按需懒挂载。
// 复用完整的 UpdateSettingsPanel（查看版本、手动检查、切换「接收测试版」、
// 实时进度下载、一键热重启与回退），不放开依赖建档的整页 /settings。
const emit = defineEmits<{ close: [] }>();

const open = ref(true);
const close = (): void => {
  emit("close");
};

const { container: dialog, initial, onKeydown } = useModalFocus(open, close);
void dialog;
void initial;
</script>

<template>
  <Teleport to="body">
    <div
      class="onboarding-update-scrim"
      data-testid="onboarding-update-scrim"
      @pointerdown.self="close"
    >
      <section
        ref="dialog"
        class="onboarding-update-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="onboarding-update-title"
        data-testid="onboarding-update-dialog"
        tabindex="-1"
        @keydown="onKeydown"
      >
        <header class="onboarding-update-head">
          <h2 id="onboarding-update-title">
            应用更新
          </h2>
          <button
            ref="initial"
            type="button"
            class="onboarding-update-close"
            aria-label="关闭应用更新"
            data-testid="onboarding-update-close"
            @click="close"
          >
            <X
              :size="18"
              :stroke-width="1.8"
              aria-hidden="true"
            />
          </button>
        </header>
        <div class="onboarding-update-body">
          <UpdateSettingsPanel embedded />
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.onboarding-update-scrim {
  position: fixed;
  z-index: 75;
  inset: 0;
  display: grid;
  padding: 20px;
  place-items: center;
  background: var(--scrim);
}

.onboarding-update-dialog {
  width: min(580px, 100%);
  max-height: calc(100dvh - 40px);
  overflow-y: auto;
  padding: 20px 22px 22px;
  border: 1px solid var(--rule);
  border-radius: 16px;
  background: var(--surface-pop);
  box-shadow: var(--shadow-dialog);
}

.onboarding-update-dialog:focus {
  outline: none;
}

.onboarding-update-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.onboarding-update-head h2 {
  margin: 0;
  color: var(--ink-strong);
  font-size: 17px;
  line-height: 1.4;
}

.onboarding-update-close {
  display: grid;
  flex: none;
  width: 40px;
  height: 40px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-soft);
  place-items: center;
}

.onboarding-update-close:hover {
  background: var(--surface-sunken);
  color: var(--ink-strong);
}

.onboarding-update-close:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.onboarding-update-body :deep(.settings-group) {
  margin: 0;
}

@media (max-width: 47.99rem) {
  .onboarding-update-scrim {
    padding: 0;
    place-items: end center;
  }

  .onboarding-update-dialog {
    width: 100%;
    max-height: calc(100dvh - 16px);
    padding: 16px 18px max(20px, env(safe-area-inset-bottom));
    border-radius: 16px 16px 0 0;
  }

  .onboarding-update-close {
    width: 44px;
    height: 44px;
  }
}
</style>
