<script setup lang="ts">
import { ShieldCheck } from "@lucide/vue";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId } from "vue";
import { ArchiveApiError } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import PasswordInput from "@/components/PasswordInput.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { useCapabilityStore } from "@/stores/capabilities";

const props = withDefaults(
  defineProps<{
    setup?: boolean;
    disabled?: boolean;
    hideHeading?: boolean;
    heading?: string;
    description?: string | null;
    autofocus?: boolean;
  }>(),
  {
    setup: false,
    disabled: false,
    hideHeading: false,
    heading: "确认身份",
    description: null,
    autofocus: false,
  },
);

const emit = defineEmits<{ submit: [] }>();
const api = useArchiveApi();
const capabilities = useCapabilityStore();
const totpInputId = useId();
const totpHintId = useId();
const passwordInput = ref<InstanceType<typeof PasswordInput> | null>(null);
const password = ref("");
const code = ref("");
const forced = ref(false);
const confirmedUntil = ref(0);
const confirmed = computed(() => confirmedUntil.value > 0);
const errorText = ref<string | null>(null);
const required = computed(() => !props.setup || forced.value);
const totp = computed(() => capabilities.states.totp === "available");

const normalizedSecondFactor = computed(() => {
  const trimmed = code.value.trim();
  const compact = trimmed.replace(/[\s-]+/g, "");
  if (/^\d{6}$/.test(compact)) return compact;
  return trimmed;
});

const secondFactorValid = computed(() => {
  const compact = code.value.replace(/[\s-]+/g, "");
  return /^\d{6}$/.test(compact) || /^[A-Za-z0-9]{8,}$/.test(compact);
});

const ready = computed(
  () =>
    !required.value ||
    confirmed.value ||
    (password.value.trim() !== "" && (!totp.value || secondFactorValid.value)),
);

const resolvedDescription = computed(() => {
  if (props.description !== null) return props.description;
  return totp.value
    ? "请输入当前远程档案的登录口令与两步验证码。"
    : "请输入当前远程档案的登录口令以继续操作。";
});

const clearError = (): void => {
  if (errorText.value !== null) errorText.value = null;
};

const onEnter = (event: KeyboardEvent): void => {
  if (props.disabled || !ready.value) return;
  const target = event.target as HTMLElement | null;
  if (target?.closest("form") !== null) return;
  event.preventDefault();
  emit("submit");
};

const clear = (): void => {
  password.value = "";
  code.value = "";
  errorText.value = null;
  confirmedUntil.value = 0;
};

const authorize = async (): Promise<boolean> => {
  if (!required.value) return true;
  if (confirmedUntil.value > Date.now() / 1000) return true;
  if (confirmed.value) {
    confirmedUntil.value = 0;
    errorText.value = "身份确认已过期，请重新输入。";
    return false;
  }
  if (!ready.value) {
    errorText.value = totp.value
      ? "请先填写登录口令与 6 位验证码或恢复码。"
      : "请先填写登录口令。";
    return false;
  }
  errorText.value = null;
  try {
    const confirmation = await api.confirmBrowserManagement(
      password.value,
      totp.value ? normalizedSecondFactor.value : "",
    );
    confirmedUntil.value = confirmation.expires_at;
    return true;
  } catch (error: unknown) {
    errorText.value = error instanceof ArchiveApiError ? error.message : "无法确认身份，请重试。";
    return false;
  } finally {
    password.value = "";
    code.value = "";
  }
};

const requireProof = (error: unknown): boolean => {
  if (error instanceof ArchiveApiError && error.code === "REMOTE_REAUTH_FRESH_REQUIRED") {
    forced.value = true;
    confirmedUntil.value = 0;
    errorText.value = "身份确认已过期，请重新输入。";
    return true;
  }
  return false;
};

onMounted(async () => {
  if (!props.autofocus || !required.value || confirmed.value) return;
  await nextTick();
  passwordInput.value?.focus();
});

onBeforeUnmount(clear);
defineExpose({ ready, authorize, requireProof, clear });
</script>

<template>
  <fieldset
    v-if="required && !confirmed"
    class="server-management-proof"
    :class="{ 'is-framed': !hideHeading }"
    :disabled="disabled"
  >
    <legend class="proof-legend-sr">
      {{ heading }}
    </legend>
    <div
      v-if="!hideHeading"
      class="proof-head"
    >
      <ShieldCheck
        :size="16"
        :stroke-width="2"
        class="proof-head-icon"
        aria-hidden="true"
      />
      <span>{{ heading }}</span>
    </div>
    <p
      v-if="resolvedDescription"
      class="proof-desc"
    >
      {{ resolvedDescription }}
    </p>
    <div class="proof-fields">
      <label class="proof-field settings-field">
        <span class="proof-field-label">登录口令</span>
        <PasswordInput
          ref="passwordInput"
          v-model="password"
          autocomplete="current-password"
          placeholder="输入登录口令"
          :aria-invalid="errorText !== null ? 'true' : undefined"
          @input="clearError"
          @keydown.enter="onEnter"
        />
      </label>
      <div
        v-if="totp"
        class="proof-field settings-field"
      >
        <label
          :for="totpInputId"
          class="proof-field-label"
        >两步验证码</label>
        <input
          :id="totpInputId"
          v-model="code"
          type="text"
          class="proof-code-input"
          autocomplete="one-time-code"
          spellcheck="false"
          placeholder="6 位验证码或恢复码"
          :aria-describedby="totpHintId"
          :aria-invalid="errorText !== null ? 'true' : undefined"
          @input="clearError"
          @keydown.enter="onEnter"
        >
        <small
          :id="totpHintId"
          class="proof-hint"
        >打开验证器查看 6 位动态码，也可输入恢复码</small>
      </div>
    </div>
  </fieldset>
  <AppNotice
    v-if="required && confirmed"
    tone="safe"
    layout="inline"
    class="proof-status"
    :class="{ 'is-framed': !hideHeading }"
  >
    身份已确认
  </AppNotice>
  <AppNotice
    v-if="errorText"
    tone="danger"
    layout="inline"
    class="proof-error"
    :class="{ 'is-framed': !hideHeading }"
  >
    {{ errorText }}
  </AppNotice>
</template>

<style scoped>
.server-management-proof {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-width: 440px;
  margin: 12px 0 0;
  padding: 0;
  border: 0;
}

.server-management-proof.is-framed {
  max-width: 480px;
  margin: 16px 0 0;
  padding: 16px 18px;
  border: 1px solid var(--rule);
  border-radius: 12px;
  background: var(--surface-sunken);
}

.proof-legend-sr {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  white-space: nowrap;
  border: 0;
  clip-path: inset(50%);
}

.proof-head {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--ink-strong);
  font-size: 14px;
  font-weight: 700;
  line-height: 1.4;
}

.proof-head-icon {
  flex: none;
  color: var(--accent-ink);
}

.proof-desc {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.6;
}

.proof-fields {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.proof-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  margin: 0;
}

.proof-field-label {
  color: var(--ink-strong);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

.proof-code-input {
  display: block;
  width: 100%;
  min-width: 0;
  min-height: 44px;
  padding: 10px 12px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
  color: var(--ink);
  font-family: ui-monospace, sfmono-regular, consolas, "Liberation Mono", monospace;
  font-size: 15px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.1em;
  line-height: 20px;
}

.proof-code-input::placeholder {
  font-family: var(--font-body);
  font-size: 13px;
  letter-spacing: normal;
  color: var(--ink-faint);
}

.proof-code-input:focus-visible {
  border-color: var(--focus-ring);
  outline: none;
  box-shadow: 0 0 0 3px var(--focus-glow);
}

.proof-code-input[aria-invalid="true"] {
  border-color: var(--danger);
}

.proof-code-input[aria-invalid="true"]:focus-visible {
  border-color: var(--danger);
  outline: none;
  box-shadow: 0 0 0 3px var(--focus-glow-danger);
}

.proof-hint {
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 400;
  line-height: 1.5;
}

.proof-status,
.proof-error {
  max-width: 440px;
  margin-top: 12px;
}

.proof-status.is-framed,
.proof-error.is-framed {
  max-width: 480px;
}
</style>
