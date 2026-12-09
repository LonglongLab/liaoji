import {
  ArchiveApiError,
  type LocalSemanticConfig,
  type LocalSemanticConfigUpdate,
  type LocalSemanticProviderMode,
  type LocalSemanticStatus,
  type SemanticConfig,
  type SemanticConfigUpdate,
  type SemanticConfigVerification,
  type SemanticProviderMode,
  type SemanticStatus,
} from "@/api/archiveApi";

export type RemoteDiagnosticKind = "unbound" | "unsupported" | "disabled" | "ready" | "unknown";
export type LocalSemanticSourceKind =
  | "locked"
  | "api"
  | "remote_ready"
  | "unbound"
  | "unsupported"
  | "disabled"
  | "remote_other";

export type SemanticQuickAction = "enable" | "pause" | "resume" | "disable" | "rebuild";

export interface LocalSemanticFormState {
  provider: LocalSemanticProviderMode;
  apiBaseUrl: string;
  apiModel: string;
  apiKey: string;
  apiTimeoutSeconds: number;
  apiMaxConcurrency: number;
  minScoreThreshold: number;
}

export interface SemanticFormState {
  provider: SemanticProviderMode;
  apiBaseUrl: string;
  apiModel: string;
  apiKey: string;
  modelMirrorUrl: string;
  apiTimeoutSeconds: number;
  apiMaxConcurrency: number;
  minScoreThreshold: number;
}

export const DEFAULT_SEMANTIC_API_MODEL = "BAAI/bge-base-zh-v1.5";
export const DEFAULT_SEMANTIC_API_TIMEOUT_SECONDS = 30;
export const DEFAULT_SEMANTIC_API_MAX_CONCURRENCY = 2;
export const DEFAULT_SEMANTIC_MIN_SCORE_THRESHOLD = 0.45;

export const createSemanticFormState = (
  config: SemanticConfig | null,
): SemanticFormState => ({
  provider:
    config?.provider === "openai_compatible_api"
      ? "openai_compatible_api"
      : "builtin_onnx",
  apiBaseUrl: config?.api_base_url ?? "",
  apiModel: config?.api_model ?? DEFAULT_SEMANTIC_API_MODEL,
  apiKey: "",
  modelMirrorUrl: config?.model_mirror_url ?? "",
  apiTimeoutSeconds: config?.api_timeout_seconds ?? DEFAULT_SEMANTIC_API_TIMEOUT_SECONDS,
  apiMaxConcurrency: config?.api_max_concurrency ?? DEFAULT_SEMANTIC_API_MAX_CONCURRENCY,
  minScoreThreshold: config?.min_score_threshold ?? DEFAULT_SEMANTIC_MIN_SCORE_THRESHOLD,
});

export const createLocalSemanticFormState = (
  config: LocalSemanticConfig | null,
  remoteDisabled: boolean,
): LocalSemanticFormState => {
  let provider: LocalSemanticProviderMode;
  if (config?.provider === "openai_compatible_api") {
    provider = "openai_compatible_api";
  } else if (config?.provider === "remote_archive") {
    provider = "remote_archive";
  } else {
    provider = remoteDisabled ? "openai_compatible_api" : "remote_archive";
  }
  return {
    provider,
    apiBaseUrl: config?.api_base_url ?? "",
    apiModel: config?.api_model ?? DEFAULT_SEMANTIC_API_MODEL,
    apiKey: "",
    apiTimeoutSeconds: config?.api_timeout_seconds ?? DEFAULT_SEMANTIC_API_TIMEOUT_SECONDS,
    apiMaxConcurrency: config?.api_max_concurrency ?? DEFAULT_SEMANTIC_API_MAX_CONCURRENCY,
    minScoreThreshold: config?.min_score_threshold ?? DEFAULT_SEMANTIC_MIN_SCORE_THRESHOLD,
  };
};

const trimmedOrNull = (value: string): string | null => {
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
};

export const buildSemanticConfigPayload = (
  form: SemanticFormState,
  enabled: boolean,
  confirmRebuildOnMismatch: boolean,
): SemanticConfigUpdate => {
  const isApi = form.provider === "openai_compatible_api";
  return {
    enabled,
    provider: isApi ? "openai_compatible_api" : "builtin_onnx",
    api_base_url: isApi ? trimmedOrNull(form.apiBaseUrl) : null,
    api_model: isApi ? trimmedOrNull(form.apiModel) : null,
    api_key: isApi && form.apiKey !== "" ? form.apiKey : null,
    model_mirror_url: isApi ? null : trimmedOrNull(form.modelMirrorUrl),
    api_timeout_seconds: form.apiTimeoutSeconds,
    api_max_concurrency: form.apiMaxConcurrency,
    min_score_threshold: form.minScoreThreshold,
    confirm_rebuild_on_mismatch: confirmRebuildOnMismatch,
  };
};

export const semanticErrorMessage = (error: unknown): string => {
  if (error instanceof ArchiveApiError) {
    switch (error.code) {
      case "REMOTE_REAUTH_FRESH_REQUIRED":
        return "请再次确认身份后继续。";
      case "SEMANTIC_SPACE_MISMATCH":
        return "目标向量空间与现有索引不兼容，需确认重建。";
      case "SEMANTIC_MODEL_DOWNLOAD_FAILED":
        return "模型下载或校验失败；字面检索与同步不受影响。";
      case "SEMANTIC_CONFIG_UNREADABLE":
        return "语义配置密钥不可读，需重新填写后保存。";
      case "SEMANTIC_BUSY":
        return "语义引擎当前较忙，请稍后重试。";
      case "SEMANTIC_UNAVAILABLE":
        return "语义服务暂不可用；字面检索与同步不受影响。";
      case "SEMANTIC_CONFIG_INVALID":
        return error.message || "语义配置参数无效，请检查后重试。";
      default:
        return error.message || "操作失败；字面检索与同步不受影响。";
    }
  }
  return "操作失败；字面检索与同步不受影响。";
};

export const formatBytesProgress = (
  downloadedBytes: number | null,
  totalBytes: number | null,
): string => {
  const downloaded = downloadedBytes ?? 0;
  const toMb = (bytes: number): string => `${String(Math.round(bytes / (1024 * 1024)))} MB`;
  if (totalBytes === null || totalBytes <= 0) return toMb(downloaded);
  const pct = Math.max(0, Math.min(100, Math.round((downloaded / totalBytes) * 100)));
  return `${String(pct)}% · ${String(Math.round(downloaded / (1024 * 1024)))} / ${toMb(totalBytes)}`;
};

export const formatCanaryCosine = (cosine: number | null): string =>
  cosine === null ? "—" : cosine.toFixed(4);

export const formatCoveredMonth = (coveredUntil: number | null): string | null => {
  if (coveredUntil === null) return null;
  const date = new Date(coveredUntil * 1000);
  return `${String(date.getFullYear())}-${String(date.getMonth() + 1).padStart(2, "0")}`;
};

export const statusBadgeMeta = (
  status: SemanticStatus | null,
): { label: string; tone: "ok" | "warn" | "danger" | "run" | "neutral" } => {
  if (status === null || !status.enabled || status.state === "disabled") {
    return { label: "未开启", tone: "neutral" };
  }
  if (status.state === "model_downloading") {
    return { label: status.paused ? "下载已暂停" : "下载模型中", tone: "run" };
  }
  if (status.state === "building") {
    const pct = Math.max(0, Math.min(100, Math.round(status.indexed_ratio * 100)));
    return {
      label: status.paused ? `回填已暂停 ${String(pct)}%` : `构建中 ${String(pct)}%`,
      tone: "run",
    };
  }
  if (status.state === "ready") {
    return {
      label: status.provider === "openai_compatible_api" ? "外部 API 已就绪" : "已就绪",
      tone: "ok",
    };
  }
  if (status.state === "space_mismatch") {
    return { label: "空间不兼容", tone: "warn" };
  }
  return { label: "暂不可用", tone: "danger" };
};

export const isSpaceMismatchVerification = (
  result: SemanticConfigVerification | null,
): boolean =>
  result !== null &&
  (result.requires_rebuild ||
    (!result.space_compatible && result.failure_code === "SEMANTIC_SPACE_MISMATCH"));

export const resolveRemoteDiagnosticKind = (
  config: LocalSemanticConfig | null,
  status: LocalSemanticStatus | null,
): RemoteDiagnosticKind => {
  const configured = status?.remote_configured ?? config?.remote_configured ?? false;
  if (!configured) return "unbound";
  if (status === null) return "unknown";
  if (status.remote_semantic_enabled === true) return "ready";
  if (status.remote_semantic_enabled === false) {
    if (
      status.remote_backend_type === "self_hosted_sqlite" &&
      status.remote_semantic_state === "disabled"
    ) {
      return "disabled";
    }
    return "unsupported";
  }
  return "unknown";
};

export const hasSavedLocalCustomApi = (config: LocalSemanticConfig | null): boolean =>
  config !== null &&
  config.credentials_readable &&
  config.api_base_url !== null &&
  config.api_base_url.trim() !== "" &&
  config.api_model !== null &&
  config.api_model.trim() !== "";

export const resolveQuickEnableLocalProvider = (
  config: LocalSemanticConfig | null,
  remoteKind: RemoteDiagnosticKind,
): "remote_archive" | "openai_compatible_api" | null => {
  if (config?.credentials_readable === false) return null;
  const hasApi = hasSavedLocalCustomApi(config);
  const remoteReady = remoteKind === "ready";
  if (config?.provider === "openai_compatible_api" && hasApi) {
    return "openai_compatible_api";
  }
  if (config?.provider === "remote_archive" && remoteReady) {
    return "remote_archive";
  }
  if (remoteReady) return "remote_archive";
  if (hasApi) return "openai_compatible_api";
  return null;
};

export const resolveLocalSourceKind = (
  config: LocalSemanticConfig | null,
  remoteKind: RemoteDiagnosticKind,
  remoteDisabled: boolean,
): LocalSemanticSourceKind => {
  if (config?.credentials_readable === false) return "locked";
  if (
    (config?.provider === "openai_compatible_api" &&
      (config.enabled || hasSavedLocalCustomApi(config))) ||
    (hasSavedLocalCustomApi(config) && remoteDisabled)
  ) {
    return "api";
  }
  if (remoteKind === "ready") return "remote_ready";
  if (remoteKind === "unbound") return "unbound";
  if (remoteKind === "unsupported") return "unsupported";
  if (remoteKind === "disabled") return "disabled";
  return "remote_other";
};

export const formatLocalApiSourceSummary = (config: LocalSemanticConfig | null): string => {
  if (config === null) return "自定义 API";
  const parts = ["自定义 API"];
  if (config.api_model !== null && config.api_model.trim() !== "") {
    parts.push(config.api_model.trim());
  }
  if (config.api_key_hint !== null && config.api_key_hint.trim() !== "") {
    parts.push(config.api_key_hint.trim());
  }
  return parts.join(" · ");
};

export const formatLocalSemanticMainSub = (
  status: LocalSemanticStatus | null,
  canEnableDirectly: boolean,
): string => {
  if (status === null || !status.enabled || status.state === "disabled") {
    return canEnableDirectly
      ? "按含义补充搜索结果，本机不下载模型"
      : "需先配置向量来源才能开启";
  }
  if (status.state === "building") {
    return status.paused
      ? "回填已暂停，可搜索已建完范围"
      : "正在按时间倒序回填，不影响字面搜索";
  }
  if (status.state === "ready") {
    return status.provider === "openai_compatible_api"
      ? "自定义 API 已就绪，本机搜索已启用语义补充"
      : "已就绪，本机搜索已启用语义补充";
  }
  if (status.state === "space_mismatch") return "向量空间已变化，需确认重建后继续";
  return "当前暂不可用，离线字面搜索不受影响";
};

export const buildLocalSemanticPayload = (
  form: LocalSemanticFormState,
  enabled: boolean,
  confirmRebuildOnMismatch: boolean,
  clearIndex = false,
): LocalSemanticConfigUpdate => {
  const baseUrl = trimmedOrNull(form.apiBaseUrl);
  const model = trimmedOrNull(form.apiModel);
  const hasCompleteApi = baseUrl !== null && model !== null;
  let provider: LocalSemanticProviderMode;
  if (enabled) {
    provider =
      form.provider === "openai_compatible_api"
        ? "openai_compatible_api"
        : "remote_archive";
  } else if (form.provider === "openai_compatible_api" && hasCompleteApi) {
    provider = "openai_compatible_api";
  } else if (form.provider === "remote_archive") {
    provider = "remote_archive";
  } else {
    provider = "disabled";
  }
  const isApi = provider === "openai_compatible_api";
  return {
    enabled,
    provider,
    api_base_url: isApi ? baseUrl : null,
    api_model: isApi ? model : null,
    api_key: isApi && form.apiKey !== "" ? form.apiKey : null,
    api_timeout_seconds: form.apiTimeoutSeconds,
    api_max_concurrency: form.apiMaxConcurrency,
    min_score_threshold: form.minScoreThreshold,
    confirm_rebuild_on_mismatch: confirmRebuildOnMismatch,
    clear_index: clearIndex,
  };
};

export const semanticProbeFailureMessage = (failureCode: string | null): string => {
  switch (failureCode) {
    case "REMOTE_NOT_CONFIGURED":
      return "尚未配对远程档案。";
    case "REMOTE_SEMANTIC_UNSUPPORTED":
      return "已配对远端不支持语义向量化。";
    case "SEMANTIC_DISABLED":
      return "请先在远端设置中开启语义检索。";
    case "SEMANTIC_CONFIG_INVALID":
      return "向量接口拒绝了请求，请检查地址、模型与密钥。";
    case "SEMANTIC_BUSY":
      return "向量接口当前繁忙或触发限流，请稍后重试。";
    case "SEMANTIC_CONFIG_UNREADABLE":
      return "已保存的 API 密钥不可读，请重新输入后再测试。";
    default:
      return "未能连接到向量服务，请检查接口地址与密钥。";
  }
};

export const localProbeFailureMessage = semanticProbeFailureMessage;
