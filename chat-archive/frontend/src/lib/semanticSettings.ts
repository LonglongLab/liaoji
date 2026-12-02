import {
  ArchiveApiError,
  type SemanticConfig,
  type SemanticConfigUpdate,
  type SemanticConfigVerification,
  type SemanticProviderMode,
  type SemanticStatus,
} from "@/api/archiveApi";

export type SemanticQuickAction = "enable" | "pause" | "resume" | "disable" | "rebuild";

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

export const createSemanticFormState = (
  config: SemanticConfig | null,
): SemanticFormState => ({
  provider:
    config?.provider === "openai_compatible_api"
      ? "openai_compatible_api"
      : "builtin_onnx",
  apiBaseUrl: config?.api_base_url ?? "",
  apiModel: config?.api_model ?? "BAAI/bge-base-zh-v1.5",
  apiKey: "",
  modelMirrorUrl: config?.model_mirror_url ?? "",
  apiTimeoutSeconds: config?.api_timeout_seconds ?? 30,
  apiMaxConcurrency: config?.api_max_concurrency ?? 2,
  minScoreThreshold: config?.min_score_threshold ?? 0.45,
});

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
