<script setup lang="ts">
import { useQuery } from "@tanstack/vue-query";
import { computed, reactive, ref, watch } from "vue";

import {
  ArchiveApiError,
  type SemanticConfig,
  type SemanticConfigUpdate,
  type SemanticConfigVerification,
  type SemanticProviderMode,
  type SemanticStatus,
} from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import SemanticConfigForm from "@/components/SemanticConfigForm.vue";
import SemanticSpaceMismatchDialog from "@/components/SemanticSpaceMismatchDialog.vue";
import SemanticStatusOverview from "@/components/SemanticStatusOverview.vue";
import ServerManagementFields from "@/components/ServerManagementFields.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import AppAction from "@/components/ui/AppAction.vue";
import {
  buildSemanticConfigPayload,
  createSemanticFormState,
  isSpaceMismatchVerification,
  semanticErrorMessage,
  semanticProbeFailureMessage,
  statusBadgeMeta,
  type SemanticQuickAction,
} from "@/lib/semanticSettings";
import { useCapabilityStore } from "@/stores/capabilities";

const api = useArchiveApi();
const capabilities = useCapabilityStore();

const configQuery = useQuery({
  queryKey: ["remote-semantic-config"] as const,
  queryFn: (): Promise<SemanticConfig> => api.getRemoteSemanticConfig(),
  retry: false,
});

const statusQuery = useQuery({
  queryKey: ["remote-semantic-status"] as const,
  queryFn: (): Promise<SemanticStatus> => api.getRemoteSemanticStatus(),
  retry: false,
  refetchInterval: (query) => {
    const data = query.state.data;
    if (data === undefined || data.paused) return false;
    return data.state === "model_downloading" || data.state === "building" ? 2000 : false;
  },
});

const config = computed(() => configQuery.data.value ?? null);
const status = computed(() => statusQuery.data.value ?? null);
const loading = computed(
  () =>
    (configQuery.isLoading.value && config.value === null) ||
    (statusQuery.isLoading.value && status.value === null),
);
const loadErrorText = computed(() => {
  if (config.value !== null || status.value !== null) return null;
  const err = configQuery.error.value ?? statusQuery.error.value;
  return err === null ? null : semanticErrorMessage(err);
});

const badge = computed(() => statusBadgeMeta(status.value));

const configOpen = ref(false);
const busy = ref(false);
const noticeText = ref<string | null>(null);
const errorText = ref<string | null>(null);
const verification = ref<SemanticConfigVerification | null>(null);
const mismatchOpen = ref(false);
const mismatchError = ref<string | null>(null);
const pendingMismatchPayload = ref<SemanticConfigUpdate | null>(null);
const pendingAction = ref<SemanticQuickAction | null>(null);
const configFormRef = ref<{
  authorize: () => Promise<boolean>;
  requireProof: (err: unknown) => boolean;
  clear: () => void;
} | null>(null);
const actionProof = ref<ServerManagementHandle | null>(null);
const mismatchDialogRef = ref<{ requireProof: (err: unknown) => boolean } | null>(null);

const form = reactive(createSemanticFormState(null));

const syncFormFromConfig = (cfg: SemanticConfig | null): void => {
  Object.assign(form, createSemanticFormState(cfg));
};

watch(config, (cfg) => {
  if (!configOpen.value && cfg !== null) {
    syncFormFromConfig(cfg);
  }
});

watch(
  () => status.value?.state,
  (next, prev) => {
    if (prev !== undefined && next !== prev && (next === "ready" || next === "disabled" || next === "degraded" || next === "space_mismatch")) {
      void configQuery.refetch();
      void capabilities.refresh(api);
    }
  },
);

const refreshAll = async (): Promise<void> => {
  await Promise.all([configQuery.refetch(), statusQuery.refetch()]);
  await capabilities.refresh(api);
};

const openEditor = (provider?: SemanticProviderMode): void => {
  syncFormFromConfig(config.value);
  if (provider !== undefined) form.provider = provider;
  verification.value = null;
  errorText.value = null;
  configOpen.value = true;
};

const closeEditor = (): void => {
  configOpen.value = false;
  syncFormFromConfig(config.value);
  verification.value = null;
  errorText.value = null;
  configFormRef.value?.clear();
};

const openMismatchFromVerification = (
  result: SemanticConfigVerification | null,
  payload: SemanticConfigUpdate,
): void => {
  pendingMismatchPayload.value = payload;
  mismatchError.value = null;
  if (result !== null) verification.value = result;
  mismatchOpen.value = true;
};

const openMismatchFromStatus = (): void => {
  openMismatchFromVerification(
    null,
    buildSemanticConfigPayload(createSemanticFormState(config.value), true, false),
  );
};

const closeMismatchDialog = (): void => {
  mismatchOpen.value = false;
  pendingMismatchPayload.value = null;
};

const runQuickMutation = async (kind: SemanticQuickAction): Promise<void> => {
  if (busy.value) return;
  busy.value = true;
  errorText.value = null;
  noticeText.value = null;
  const enablePayload =
    kind === "enable"
      ? buildSemanticConfigPayload(createSemanticFormState(config.value), true, false)
      : null;
  try {
    if (enablePayload !== null) {
      await api.updateRemoteSemanticConfig(enablePayload);
      noticeText.value = "已开启语义检索。";
    } else if (kind === "disable") {
      await api.updateRemoteSemanticConfig(
        buildSemanticConfigPayload(createSemanticFormState(config.value), false, false),
      );
      noticeText.value = "已停用语义检索，已保留引擎配置。";
    } else if (kind === "pause") {
      await api.rebuildRemoteSemanticIndex({ confirm: true, action: "pause" });
      noticeText.value = "已暂停当前任务。";
    } else if (kind === "resume") {
      await api.rebuildRemoteSemanticIndex({ confirm: true, action: "resume" });
      noticeText.value = "已恢复任务。";
    } else {
      await api.rebuildRemoteSemanticIndex({ confirm: true, action: "rebuild" });
      noticeText.value = "已触发按时间倒序重建索引。";
    }
    pendingAction.value = null;
    actionProof.value?.clear();
    await refreshAll();
  } catch (error: unknown) {
    if (error instanceof ArchiveApiError && error.code === "REMOTE_REAUTH_FRESH_REQUIRED") {
      pendingAction.value = kind;
      return;
    }
    if (error instanceof ArchiveApiError && error.code === "SEMANTIC_SPACE_MISMATCH") {
      openMismatchFromVerification(
        null,
        enablePayload ?? buildSemanticConfigPayload(createSemanticFormState(config.value), true, false),
      );
      return;
    }
    errorText.value = semanticErrorMessage(error);
  } finally {
    busy.value = false;
  }
};

const confirmPendingAction = async (): Promise<void> => {
  const action = pendingAction.value;
  const manager = actionProof.value;
  if (action === null || manager === null || !manager.ready || busy.value) return;
  busy.value = true;
  let verified: boolean;
  try {
    verified = await manager.authorize();
  } finally {
    busy.value = false;
  }
  if (!verified) return;
  pendingAction.value = null;
  manager.clear();
  await runQuickMutation(action);
};

const runProbeTest = async (): Promise<void> => {
  if (busy.value) return;
  busy.value = true;
  errorText.value = null;
  noticeText.value = null;
  try {
    if (configFormRef.value !== null && !(await configFormRef.value.authorize())) return;
    const payload = buildSemanticConfigPayload(form, true, false);
    const result = await api.testRemoteSemanticConfig(payload);
    verification.value = result;
    if (isSpaceMismatchVerification(result)) {
      openMismatchFromVerification(result, payload);
    } else if (!result.reachable) {
      errorText.value = semanticProbeFailureMessage(result.failure_code);
    } else {
      noticeText.value = "探针握手通过，可无缝复用当前向量空间。";
    }
  } catch (error: unknown) {
    if (!configFormRef.value?.requireProof(error)) {
      errorText.value = semanticErrorMessage(error);
    }
  } finally {
    busy.value = false;
  }
};

const saveConfig = async (confirmRebuildOnMismatch: boolean): Promise<void> => {
  if (busy.value) return;
  busy.value = true;
  errorText.value = null;
  mismatchError.value = null;
  noticeText.value = null;
  const payload = confirmRebuildOnMismatch
    ? {
        ...(pendingMismatchPayload.value ??
          buildSemanticConfigPayload(createSemanticFormState(config.value), true, false)),
        confirm_rebuild_on_mismatch: true,
      }
    : buildSemanticConfigPayload(form, true, false);
  try {
    if (
      !confirmRebuildOnMismatch &&
      configFormRef.value !== null &&
      !(await configFormRef.value.authorize())
    ) {
      return;
    }
    await api.updateRemoteSemanticConfig(payload);
    mismatchOpen.value = false;
    pendingMismatchPayload.value = null;
    configOpen.value = false;
    form.apiKey = "";
    configFormRef.value?.clear();
    noticeText.value = confirmRebuildOnMismatch
      ? "已清空旧向量空间并开始重建。"
      : "语义配置已加密保存。";
    await refreshAll();
  } catch (error: unknown) {
    if (confirmRebuildOnMismatch) {
      if (!mismatchDialogRef.value?.requireProof(error)) {
        mismatchError.value = semanticErrorMessage(error);
      }
    } else if (error instanceof ArchiveApiError && error.code === "SEMANTIC_SPACE_MISMATCH") {
      openMismatchFromVerification(verification.value, payload);
    } else if (!configFormRef.value?.requireProof(error)) {
      errorText.value = semanticErrorMessage(error);
    }
  } finally {
    busy.value = false;
  }
};

const updateFormField = (
  field: "apiBaseUrl" | "apiModel" | "apiKey" | "modelMirrorUrl",
  value: string,
): void => {
  form[field] = value;
  if (field !== "modelMirrorUrl") verification.value = null;
};

const mismatchCurrentSpace = computed(
  () => verification.value?.current_vector_space_id ?? status.value?.vector_space_id ?? config.value?.active_vector_space_id ?? null,
);
const mismatchTargetSpace = computed(() => {
  const verifiedTarget = verification.value?.target_vector_space_id;
  if (verifiedTarget !== undefined && verifiedTarget !== null) {
    return verifiedTarget;
  }
  const targetProvider = pendingMismatchPayload.value?.provider ?? form.provider;
  if (targetProvider === "builtin_onnx") {
    return "bge-base-zh-v1.5";
  }
  const model = pendingMismatchPayload.value?.api_model ?? form.apiModel.trim();
  return model === "" ? "未知" : model;
});
</script>

<template>
  <div
    class="semantic-settings-panel"
    data-testid="semantic-settings-panel"
  >
    <div class="settings-overview">
      <div class="settings-overview-title">
        <span>语义检索（检索增强）</span>
        <span
          class="settings-pill"
          :class="`is-${badge.tone}`"
          data-testid="semantic-status-badge"
        >{{ badge.label }}</span>
      </div>

      <div
        v-if="loading"
        class="settings-skeleton"
        role="status"
        aria-label="正在读取语义配置"
      />

      <div
        v-else-if="loadErrorText !== null"
        class="settings-banner is-danger"
        role="alert"
      >
        <div class="settings-banner-main">
          <strong>无法读取语义配置</strong>
          <p>{{ loadErrorText }}</p>
        </div>
        <div class="settings-banner-actions">
          <AppAction
            type="button"
            variant="secondary"
            @click="refreshAll"
          >
            重试
          </AppAction>
        </div>
      </div>

      <template v-else>
        <div
          v-if="config?.credentials_readable === false"
          class="settings-banner is-danger"
          role="alert"
          data-testid="semantic-credentials-locked"
        >
          <div class="settings-banner-main">
            <strong>外部 API 密钥当前不可读</strong>
            <p>当前密钥不可读，请重新填写并保存配置。</p>
          </div>
          <div class="settings-banner-actions">
            <AppAction
              type="button"
              variant="secondary"
              @click="openEditor('openai_compatible_api')"
            >
              重新配置
            </AppAction>
          </div>
        </div>

        <div
          v-if="noticeText !== null"
          class="settings-banner is-ok"
          role="status"
        >
          <div class="settings-banner-main">
            <p>{{ noticeText }}</p>
          </div>
        </div>

        <div
          v-if="errorText !== null"
          class="settings-banner is-danger"
          role="alert"
        >
          <div class="settings-banner-main">
            <p>{{ errorText }}</p>
          </div>
        </div>

        <SemanticStatusOverview
          v-if="status !== null"
          :config="config"
          :status="status"
          :busy="busy"
          :config-open="configOpen"
          @action="runQuickMutation"
          @open-editor="openEditor($event)"
          @toggle-editor="configOpen ? closeEditor() : openEditor()"
          @open-mismatch="openMismatchFromStatus"
        />

        <div
          v-if="pendingAction !== null"
          class="semantic-inline-proof"
          data-testid="semantic-inline-proof"
        >
          <ServerManagementFields
            ref="actionProof"
            :disabled="busy"
            :autofocus="true"
            description="此操作需要重新确认远程档案登录口令。"
            @submit="confirmPendingAction"
          />
          <div class="settings-banner-actions">
            <AppAction
              type="button"
              variant="primary"
              :disabled="busy || actionProof?.ready !== true"
              data-testid="semantic-inline-proof-submit"
              @click="confirmPendingAction"
            >
              确认并继续
            </AppAction>
            <AppAction
              type="button"
              variant="quiet"
              :disabled="busy"
              @click="pendingAction = null; actionProof?.clear()"
            >
              取消
            </AppAction>
          </div>
        </div>
      </template>
    </div>

    <SemanticConfigForm
      v-if="configOpen"
      ref="configFormRef"
      :form="form"
      :has-saved-api-key="config?.has_api_key === true"
      :api-key-hint="config?.api_key_hint ?? null"
      :busy="busy"
      :verification="verification"
      @select-provider="form.provider = $event; verification = null"
      @update-field="updateFormField"
      @test="runProbeTest"
      @save="saveConfig(false)"
      @close="closeEditor"
    />

    <SemanticSpaceMismatchDialog
      ref="mismatchDialogRef"
      :open="mismatchOpen"
      :busy="busy"
      :current-space-id="mismatchCurrentSpace"
      :current-dim="verification?.current_dim ?? null"
      :target-space-id="mismatchTargetSpace"
      :target-dim="verification?.target_dim ?? null"
      :canary-cosine="verification?.canary_cosine ?? null"
      :error-text="mismatchError"
      @close="closeMismatchDialog"
      @confirm="saveConfig(true)"
    />
  </div>
</template>
