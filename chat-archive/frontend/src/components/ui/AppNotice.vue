<script setup lang="ts">
import { AlertCircle, CheckCircle2, Info, TriangleAlert, X } from "@lucide/vue";
import { piniaSymbol } from "pinia";
import { Comment, computed, Fragment, inject, Text, useSlots, type VNode } from "vue";

import { archiveApiKey } from "@/api/injection";
import DiagnosticReportLink from "@/components/ui/DiagnosticReportLink.vue";
import { capabilityState } from "@/lib/capabilities";
import { useCapabilityStore } from "@/stores/capabilities";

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
    /** 后端稳定错误代号（可选）；传值或 `tone === "danger"` 时在本机端自动挂出方案 A 轻链。 */
    errorCode?: string | null;
    /** 显式控制是否显示本机诊断轻链；纯输入校验或已有专属上报按钮时传 `false` 关闭。 */
    reportable?: boolean | null;
  }>(),
  {
    tone: "info",
    layout: "callout",
    title: null,
    role: null,
    icon: true,
    dismissible: false,
    dismissLabel: "关闭提示",
    errorCode: null,
    reportable: null,
  },
);

const emit = defineEmits<{ dismiss: [] }>();
const slots = useSlots();
const api = inject(archiveApiKey, null);
const pinia = inject(piniaSymbol, null);
const capabilities = pinia !== null ? useCapabilityStore(pinia) : null;

const hasVisibleVNodes = (nodes: VNode[]): boolean =>
  nodes.some((node) => {
    if (node.type === Comment) return false;
    if (node.type === Text) return typeof node.children === "string" && node.children.trim() !== "";
    if (node.type === Fragment) {
      return Array.isArray(node.children) && hasVisibleVNodes(node.children as VNode[]);
    }
    return true;
  });

const resolvedRole = computed(() => props.role ?? (props.tone === "danger" ? "alert" : "status"));
const hasActions = computed(() => Boolean(slots.actions));
const hasBody = computed(() => {
  const render = slots.default;
  return render !== undefined && hasVisibleVNodes(render());
});

const canReportDiagnostic = computed(() => {
  if (props.reportable === false) return false;
  const eligible =
    props.reportable === true ||
    props.tone === "danger" ||
    (props.errorCode !== null && props.errorCode.trim() !== "");
  if (!eligible || api === null || capabilities === null) return false;
  return (
    capabilities.deployment === "local" &&
    capabilityState(capabilities.deployment, capabilities.states, "feedback") !== "unsupported"
  );
});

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
      <div
        v-if="hasBody || canReportDiagnostic"
        class="app-notice__body"
        :class="{ 'app-notice__body--with-report': canReportDiagnostic && hasBody }"
      >
        <slot />
        <DiagnosticReportLink
          v-if="canReportDiagnostic"
          :compact="layout === 'bar'"
          :standalone="!hasBody"
          :error-code="errorCode"
        />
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
