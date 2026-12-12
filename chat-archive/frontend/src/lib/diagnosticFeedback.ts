import type { Router } from "vue-router";

import type { ArchiveApi, DiagnosticScalar, FaultDiagnostic } from "@/api/archiveApi";
import {
  getLastApiError,
  sanitizeApiEndpoint,
  sanitizeDiagnosticToken,
  type RecordedApiError,
} from "@/lib/lastApiError";
import { openPlatformFeedback } from "@/lib/platformFeedback";

export interface OpenDiagnosticFeedbackOptions {
  /**
   * 为 `true`（报错条点击「排查并反馈」）时，始终预选 `"bug"` 并尽力附带最新脱敏诊断摘要；
   * 为 `false`（顶栏通用「反馈」入口）时，仅在存在最近故障或体检失败项时附带诊断并预选 `"bug"`，
   * 否则保持普通产品建议模式。
   */
  readonly forceBug?: boolean;
  /** 当前报错卡片已知的后端错误代号（可选，用于后端未记录最近故障时的前端兜底）。 */
  readonly errorCode?: string | null;
}

const extractUiRoute = (router: Router | null): string | null => {
  if (router === null) return null;
  const current = router.currentRoute.value;
  const matched = current.matched;
  const matchedTemplate = matched.length > 0 ? matched[matched.length - 1]?.path : undefined;
  if (!matchedTemplate) {
    if (!current.path) return null;
    const sanitized = sanitizeApiEndpoint(current.path);
    return sanitized === "api.root" ? "root" : sanitized;
  }
  const normalized = matchedTemplate
    .split("/")
    .filter((seg) => seg !== "")
    .map((seg) => (seg.startsWith(":") ? "id" : seg))
    .join(".");
  if (!normalized) return "root";
  return sanitizeDiagnosticToken(normalized, "ui");
};

const attachUiRoute = (
  diagnostic: FaultDiagnostic,
  uiRoute: string | null,
): FaultDiagnostic => {
  if (uiRoute === null) return diagnostic;
  const existingContexts = diagnostic.contexts ?? {};
  const existingUi = existingContexts.ui ?? {};
  if (existingUi.route !== undefined) return diagnostic;
  return {
    ...diagnostic,
    contexts: {
      ...existingContexts,
      ui: {
        ...existingUi,
        route: uiRoute,
      },
    },
  };
};

const buildClientFallbackDiagnostic = (
  base: FaultDiagnostic | undefined,
  explicitErrorCode: string | null,
  recentApi: RecordedApiError | null,
  uiRoute: string | null,
): FaultDiagnostic => {
  const normalizedExplicit =
    explicitErrorCode !== null
      ? sanitizeDiagnosticToken(explicitErrorCode, "CLIENT_ERROR")
      : null;
  const matchedApi =
    recentApi !== null &&
    (normalizedExplicit === null || recentApi.code === normalizedExplicit)
      ? recentApi
      : null;
  const resolvedCode = sanitizeDiagnosticToken(
    normalizedExplicit ?? matchedApi?.code,
    "CLIENT_ERROR",
  );
  const stageToken = matchedApi?.endpoint ?? uiRoute ?? "ui_notice";
  const baseTags: Record<string, DiagnosticScalar> = base ? { ...base.tags } : {};
  const tags: Record<string, DiagnosticScalar> = {
    ...baseTags,
    "fault.domain": "client_api",
    "fault.stage": stageToken,
    "fault.reason_code": resolvedCode,
    "fault.error_code": resolvedCode,
  };
  const baseContexts = base?.contexts ? { ...base.contexts } : {};
  const uiCtx: Record<string, DiagnosticScalar> = {
    ...(baseContexts.ui ?? {}),
  };
  if (uiRoute !== null) uiCtx.route = uiRoute;
  if (matchedApi !== null) {
    uiCtx.endpoint = matchedApi.endpoint;
    uiCtx.method = matchedApi.method;
    if (matchedApi.status !== null) uiCtx.http_status = matchedApi.status;
  }
  if (normalizedExplicit !== null) {
    uiCtx.notice_code = normalizedExplicit;
  }
  return {
    schema: "diag.v1",
    fingerprint: ["client_api", stageToken, resolvedCode],
    tags,
    contexts: {
      ...baseContexts,
      ...(Object.keys(uiCtx).length > 0 ? { ui: uiCtx } : {}),
    },
  };
};

/**
 * 统一本机故障诊断反馈入口（PSU-2.316；PSU-2.323 补齐前端报错留痕兜底与路由上下文）。
 *
 * 独立成轻量模块以便调用方测试只 mock `@/lib/platformFeedback` 的 `openPlatformFeedback`
 * 就能透传验证整条诊断附带链路。
 */
export const openDiagnosticFeedback = async (
  api: ArchiveApi,
  router: Router | null = null,
  options?: OpenDiagnosticFeedbackOptions,
): Promise<void> => {
  const forceBug = options?.forceBug === true;
  const explicitErrorCode =
    typeof options?.errorCode === "string" && options.errorCode.trim() !== ""
      ? options.errorCode.trim()
      : null;
  const uiRoute = extractUiRoute(router);

  let diagnostic: FaultDiagnostic | undefined;
  let hasProblem = false;
  if (typeof api.getDiagnosticsSummary === "function") {
    try {
      const summary = await api.getDiagnosticsSummary();
      hasProblem =
        summary.last_fault !== null ||
        summary.checks.some((check) => check.status === "fail");
      if (forceBug || hasProblem) {
        diagnostic = summary.diagnostic;
      }
    } catch {
      // 诊断汇总获取失败不阻断反馈入口。
    }
  }

  if (forceBug && !hasProblem) {
    const recentApi = getLastApiError();
    if (explicitErrorCode !== null || recentApi !== null) {
      diagnostic = buildClientFallbackDiagnostic(diagnostic, explicitErrorCode, recentApi, uiRoute);
    } else if (diagnostic !== undefined) {
      diagnostic = attachUiRoute(diagnostic, uiRoute);
    }
  } else if (diagnostic !== undefined) {
    diagnostic = attachUiRoute(diagnostic, uiRoute);
  }

  if (forceBug || hasProblem) {
    await openPlatformFeedback(
      api,
      router,
      diagnostic === undefined ? { initialType: "bug" } : { diagnostic, initialType: "bug" },
    );
    return;
  }
  await openPlatformFeedback(api, router);
};
