/**
 * 最近一次非例行 API 报错的零 PII 客户端留痕（PSU-2.323）。
 *
 * 与后端 `LastFaultRecorder` 形成双保险：
 * - 后端对核心数据接口 404 / 5xx / 未捕获异常已记录带 `chat_archive` 包内调用栈帧的 `diag.v1`；
 * - 若因网络断连、服务端重启清空内存，或客户端本地拼装错误导致后端返回空 `HEALTH_SUMMARY`，
 *   用户点击「排查并反馈 ›」时，这里留下的脱敏错误码、HTTP 状态码与脱敏端点仍可拼成有效 `diag.v1`，
 *   杜绝反馈框出现无任何定位信息的裸 `HEALTH_SUMMARY`。
 */

export interface RecordedApiError {
  readonly code: string;
  readonly status: number | null;
  readonly method: string;
  readonly endpoint: string;
  readonly recordedAt: number;
}

const DIAGNOSTIC_TOKEN_RE = /^[A-Za-z0-9_.:-]{1,64}$/;
const DRIVE_LETTER_RE = /^[A-Za-z]:/;
const LONG_HEX_RE = /^[0-9a-f]{32,}$/i;
const CN_PHONE_RE = /^1[3-9]\d{9}$/;
const CN_ID_RE = /^[1-9]\d{16}[0-9Xx]$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** 仅允许用于 `diag.v1` 字符串标量值的白名单检查（与后端 `diagnostics.py` 同口径）。 */
export const isAllowedDiagnosticToken = (value: string): boolean => {
  if (!value || value.length > 64) return false;
  if (!DIAGNOSTIC_TOKEN_RE.test(value)) return false;
  if (DRIVE_LETTER_RE.test(value)) return false;
  if (value.toLowerCase().startsWith("wxid_")) return false;
  if (LONG_HEX_RE.test(value)) return false;
  if (CN_PHONE_RE.test(value)) return false;
  if (CN_ID_RE.test(value)) return false;
  return true;
};

/** 将任意错误代号或路由段归一化为合法的 `diag.v1` token，不泄路径与账号。 */
export const sanitizeDiagnosticToken = (
  value: string | null | undefined,
  fallback = "unknown",
): string => {
  if (!value) return fallback;
  const candidate = value
    .trim()
    .replace(/[^A-Za-z0-9_.:-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 64);
  return isAllowedDiagnosticToken(candidate) ? candidate : fallback;
};

const PARAMETERIZED_PARENTS: ReadonlySet<string> = new Set([
  "sources",
  "conversations",
  "jobs",
  "attachments",
  "favorites",
  "exports",
  "shares",
  "grants",
  "messages",
  "contacts",
  "avatars",
  "issues",
  "s",
  "additions",
  "oauth",
  "objects",
  "media",
  "passkeys",
  "sessions",
  "devices",
  "imports",
]);

const STATIC_CHILD_SEGMENTS: ReadonlySet<string> = new Set([
  "probe",
  "status",
  "health",
  "summary",
  "key-acquisition",
  "import",
  "events",
  "window",
  "members",
  "content",
  "thumbnail",
  "thumbnail-url",
  "preview",
  "download",
  "report",
  "cancel",
  "pause",
  "resume",
  "verify",
  "prepare",
  "start",
  "complete",
  "widget-config",
  "contact",
  "search",
  "conversations",
  "messages",
  "attachments",
  "favorites",
  "files",
  "directory",
  "tags",
  "index",
  "rebuild",
  "reclaim",
  "cleanup",
  "check",
  "apply",
  "refresh",
  "preload",
  "backfill",
  "export",
  "semantic-search",
  "revoke",
  "retry",
  "rollback",
  "preferences",
]);

const looksLikeIdentifierSegment = (segment: string, parent: string | undefined): boolean => {
  if (segment === "") return false;
  if (STATIC_CHILD_SEGMENTS.has(segment.toLowerCase())) return false;
  if (parent !== undefined && PARAMETERIZED_PARENTS.has(parent.toLowerCase())) return true;
  if (segment.toLowerCase().startsWith("wxid_")) return true;
  if (UUID_RE.test(segment) || LONG_HEX_RE.test(segment)) return true;
  if (/^\d{4,}$/.test(segment)) return true;
  if (/^[A-Za-z0-9_-]{16,}$/.test(segment) && /\d/.test(segment)) return true;
  return false;
};

/**
 * 将请求 URL 压缩为无参数、无账号/会话 ID 的 `diag.v1` 路由段（如 `api.v1.conversations`）。
 */
export const sanitizeApiEndpoint = (rawUrl: string | null | undefined): string => {
  if (!rawUrl) return "api.unknown";
  let pathname: string;
  try {
    pathname = new URL(rawUrl, "http://127.0.0.1").pathname;
  } catch {
    pathname = rawUrl.split("?")[0]?.split("#")[0] ?? rawUrl;
  }
  const rawSegments = pathname.split("/").filter((seg) => seg !== "");
  if (rawSegments.length === 0) return "api.root";
  const normalized: string[] = [];
  for (let i = 0; i < rawSegments.length; i += 1) {
    const seg = rawSegments[i] ?? "";
    const parent = i > 0 ? rawSegments[i - 1] : undefined;
    if (looksLikeIdentifierSegment(seg, parent)) {
      normalized.push("id");
    } else {
      normalized.push(seg);
    }
  }
  return sanitizeDiagnosticToken(normalized.join("."), "api.unknown");
};

export const BENIGN_CLIENT_ERROR_CODES: ReadonlySet<string> = new Set([
  "THUMBNAIL_UNAVAILABLE",
  "REMOTE_NOT_CONFIGURED",
  "KEY_ACQUISITION_CANCELLED",
  "KEY_DISPLAY_CANCELLED",
  "REMOTE_SIGN_IN_REQUIRED",
  "REMOTE_REAUTH_REQUIRED",
  "NOT_FOUND",
]);

export const ROUTINE_PROBE_ENDPOINTS: ReadonlySet<string> = new Set([
  "api.v1.sync.health",
  "api.v1.avatars.id",
  "api.v1.attachments.id.thumbnail",
  "api.v1.remote.attachments.id.thumbnail-url",
]);

const DEFAULT_MAX_AGE_MS = 10 * 60 * 1000;

export type ApiErrorTelemetrySink = (entry: {
  readonly code: string;
  readonly status: number | null;
  readonly method: string;
  readonly url: string;
}) => void;

let lastApiError: RecordedApiError | null = null;
let apiErrorTelemetrySink: ApiErrorTelemetrySink | null = null;

/** 供本地桌面常驻探针（`feedback-widget 0.3.0`，PSU-2.337 T7）订阅 API 报错事件。 */
export const setApiErrorTelemetrySink = (sink: ApiErrorTelemetrySink | null): void => {
  apiErrorTelemetrySink = sink;
};

export const recordLastApiError = (input: {
  readonly code: string;
  readonly status?: number | null;
  readonly method?: string | null;
  readonly url?: string | null;
}): void => {
  const code = sanitizeDiagnosticToken(input.code, "UNKNOWN");
  if (BENIGN_CLIENT_ERROR_CODES.has(code)) return;
  const endpoint = sanitizeApiEndpoint(input.url);
  const status = typeof input.status === "number" && Number.isFinite(input.status) ? input.status : null;
  if (status === 404 && ROUTINE_PROBE_ENDPOINTS.has(endpoint)) return;
  const method = sanitizeDiagnosticToken((input.method ?? "UNKNOWN").toUpperCase(), "UNKNOWN");
  lastApiError = {
    code,
    status,
    method,
    endpoint,
    recordedAt: Date.now(),
  };
  try {
    apiErrorTelemetrySink?.({
      code,
      status,
      method,
      url: input.url ?? `/${endpoint.replaceAll(".", "/")}`,
    });
  } catch {
    // 旁路探针绝不干扰正常 API 错误流。
  }
};

export const getLastApiError = (maxAgeMs: number = DEFAULT_MAX_AGE_MS): RecordedApiError | null => {
  if (lastApiError === null) return null;
  if (Date.now() - lastApiError.recordedAt > maxAgeMs) {
    return null;
  }
  return lastApiError;
};

export const clearLastApiError = (): void => {
  lastApiError = null;
};
