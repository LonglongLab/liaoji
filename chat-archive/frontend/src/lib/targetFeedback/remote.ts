import type { Router } from "vue-router";

import type { ArchiveApi, DiagnosticsSummary, FaultDiagnostic } from "@/api/archiveApi";

export interface OpenDiagnosticFeedbackOptions {
  readonly forceBug?: boolean;
  readonly errorCode?: string | null;
  readonly cachedSummary?: DiagnosticsSummary | null;
  readonly preferFresh?: boolean;
}

export interface OpenPlatformFeedbackOptions {
  readonly diagnostic?: FaultDiagnostic | null;
  readonly initialType?: "bug" | "improvement" | "requirement" | "other" | null;
}

export const openDiagnosticFeedback: (
  api: ArchiveApi,
  router?: Router | null,
  options?: OpenDiagnosticFeedbackOptions,
) => Promise<void> = () => Promise.resolve();

export const openPlatformFeedback: (
  api: ArchiveApi,
  router?: Router | null,
  options?: OpenPlatformFeedbackOptions,
) => Promise<void> = () => Promise.resolve();

export const loadPlatformFeedbackTelemetry = (): Promise<null> => Promise.resolve(null);
