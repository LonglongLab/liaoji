<script setup lang="ts">
import { AlertCircle, CheckCircle2, Info, TriangleAlert, X } from "@lucide/vue";
import { computed, useSlots } from "vue";

export type AppNoticeTone = "info" | "amber" | "danger" | "safe" | "neutral";
export type AppNoticeLayout = "callout" | "bar" | "inline";

const props = withDefaults(
  defineProps<{
    tone?: AppNoticeTone;
    layout?: AppNoticeLayout;
    title?: string | null;
    role?: "alert" | "status" | "note" | null;
    icon?: boolean;
    dismissible?: boolean;
    dismissLabel?: string;
  }>(),
  {
    tone: "info",
    layout: "callout",
    title: null,
    role: null,
    icon: true,
    dismissible: false,
    dismissLabel: "关闭提示",
  },
);

const emit = defineEmits<{ dismiss: [] }>();
const slots = useSlots();

const resolvedRole = computed(() => props.role ?? (props.tone === "danger" ? "alert" : "status"));
const hasActions = computed(() => Boolean(slots.actions));
const hasBody = computed(() => Boolean(slots.default));

const toneIcon = computed(() => {
  switch (props.tone) {
    case "amber":
      return TriangleAlert;
    case "danger":
      return AlertCircle;
    case "safe":
      return CheckCircle2;
    case "neutral":
    case "info":
    default:
      return Info;
  }
});
</script>

<template>
  <div
    class="app-notice"
    :class="[`app-notice--${tone}`, `app-notice--${layout}`]"
    :role="resolvedRole"
  >
    <span v-if="icon || slots.icon" class="app-notice__icon" aria-hidden="true">
      <slot name="icon">
        <component :is="toneIcon" :size="18" :stroke-width="1.9" />
      </slot>
    </span>

    <div class="app-notice__content">
      <strong v-if="title" class="app-notice__title">{{ title }}</strong>
      <div v-if="hasBody" class="app-notice__body">
        <slot />
      </div>
      <div v-if="hasActions && layout !== 'bar'" class="app-notice__actions">
        <slot name="actions" />
      </div>
    </div>

    <div v-if="hasActions && layout === 'bar'" class="app-notice__actions">
      <slot name="actions" />
    </div>

    <button
      v-if="dismissible"
      type="button"
      class="app-notice__dismiss"
      :aria-label="dismissLabel"
      @click="emit('dismiss')"
    >
      <X :size="16" :stroke-width="2" aria-hidden="true" />
    </button>
  </div>
</template>
