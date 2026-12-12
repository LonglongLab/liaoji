import type { Router } from "vue-router";

import type { ArchiveApi } from "@/api/archiveApi";
import { openPlatformFeedback } from "@/lib/platformFeedback";

export interface OpenDiagnosticFeedbackOptions {
  /**
   * 为 `true`（报错条点击「排查并反馈」）时，始终预选 `"bug"` 并尽力附带最新脱敏诊断摘要；
   * 为 `false`（顶栏通用「反馈」入口）时，仅在存在最近故障或体检失败项时附带诊断并预选 `"bug"`，
   * 否则保持普通产品建议模式。
   */
  readonly forceBug?: boolean;
}

/**
 * 统一本机故障诊断反馈入口（PSU-2.316）。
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
  let diagnostic: Awaited<ReturnType<NonNullable<ArchiveApi["getDiagnosticsSummary"]>>>["diagnostic"] | undefined;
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
