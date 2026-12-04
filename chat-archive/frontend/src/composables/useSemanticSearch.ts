import {
  computed,
  onScopeDispose,
  ref,
  watch,
  type ComputedRef,
  type Ref,
} from "vue";

import {
  ArchiveApiError,
  type ArchiveApi,
  type RemoteSemanticSearchOptions,
  type SearchHit,
  type SearchIndexStatus,
  type SemanticRuntimeStatus,
  type SemanticSearchHit,
  type SemanticSearchPage,
} from "@/api/archiveApi";
import { isMediaCancellation } from "@/lib/mediaRequests";
import {
  mergeLiteralAndSemanticHits,
  type SemanticUiState,
} from "@/lib/semanticSearchMerge";

export type SemanticSearchFn = (
  query: string,
  options?: RemoteSemanticSearchOptions,
) => Promise<SemanticSearchPage>;

/** An index response confirms the current account's state while another query is loading. */
export function useSemanticIndexReady(
  accountId: Readonly<Ref<string | null>>,
  readStatus: () => SearchIndexStatus | null | undefined,
): ComputedRef<boolean> {
  const confirmed = computed<{ account: string | null; status: SearchIndexStatus | null }>((previous) => {
    const account = accountId.value;
    const status = readStatus() ?? (previous?.account === account ? previous.status : null);
    return { account, status };
  });
  return computed(() => confirmed.value.status !== null &&
    confirmed.value.status !== "not_initialized");
}

export interface UseSemanticSearchOptions {
  api?: Pick<ArchiveApi, "remoteSemanticSearch">;
  search?: SemanticSearchFn;
  enabled: Ref<boolean>;
  query: Ref<string>;
  sourceAccountId: Ref<string | null>;
  conversationIds: Ref<readonly string[]>;
  dateFrom: Ref<number | null>;
  dateTo: Ref<number | null>;
  literalHits: ComputedRef<readonly SearchHit[]>;
  literalLoading: ComputedRef<boolean>;
  initialExplicit?: boolean;
  debounceMs?: number;
  limit?: number;
}

export interface UseSemanticSearchReturn {
  uiState: ComputedRef<SemanticUiState>;
  dualHitKeys: ComputedRef<ReadonlySet<string>>;
  supplementHits: ComputedRef<readonly SemanticSearchHit[]>;
  semanticStatus: Ref<SemanticRuntimeStatus>;
  indexedRatio: Ref<number>;
  coveredUntil: Ref<number | null>;
  elapsedMs: Ref<number | null>;
  errorCode: Ref<string | null>;
  errorMessage: Ref<string | null>;
  loading: Ref<boolean>;
  explicitSubmitted: Ref<boolean>;
  retry: () => void;
  triggerNow: () => void;
}

const DEFAULT_DEBOUNCE_MS = 350;
const MIN_AUTO_QUERY_LENGTH = 3;
const MAX_CONVERSATION_FILTERS = 5;

const fallbackSemanticError = (error: unknown): { code: string | null; message: string } => {
  if (error instanceof ArchiveApiError) {
    return { code: error.code, message: error.message };
  }
  return {
    code: null,
    message: "语义检索暂不可用，当前显示字面结果。",
  };
};

export const useSemanticSearch = (
  options: UseSemanticSearchOptions,
): UseSemanticSearchReturn => {
  const debounceMs = options.debounceMs ?? DEFAULT_DEBOUNCE_MS;
  const rawHits = ref<readonly SemanticSearchHit[]>([]);
  const semanticStatus = ref<SemanticRuntimeStatus>("disabled");
  const indexedRatio = ref(0);
  const coveredUntil = ref<number | null>(null);
  const elapsedMs = ref<number | null>(null);
  const errorCode = ref<string | null>(null);
  const errorMessage = ref<string | null>(null);
  const loading = ref(false);
  const activeQuery = ref("");
  const explicitTriggered = ref(options.initialExplicit === true);

  let debounceTimer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | null = null;
  let requestSeq = 0;
  let lastDispatchedKey: string | null = null;

  const buildDispatchKey = (trimmedQuery: string, forceExplicit: boolean): string =>
    JSON.stringify([
      trimmedQuery,
      forceExplicit,
      options.sourceAccountId.value ?? "",
      options.conversationIds.value.slice(0, MAX_CONVERSATION_FILTERS),
      options.dateFrom.value,
      options.dateTo.value,
      options.limit ?? null,
    ]);

  const cancelInFlight = (): void => {
    controller?.abort();
    controller = null;
  };

  const resetResults = (): void => {
    rawHits.value = [];
    semanticStatus.value = options.enabled.value ? "ready" : "disabled";
    indexedRatio.value = 0;
    coveredUntil.value = null;
    elapsedMs.value = null;
    errorCode.value = null;
    errorMessage.value = null;
    loading.value = false;
  };

  const applyPage = (page: SemanticSearchPage): void => {
    rawHits.value = page.items;
    semanticStatus.value = page.semantic_status;
    indexedRatio.value = page.indexed_ratio;
    coveredUntil.value = page.covered_until;
    elapsedMs.value = page.elapsed_ms;
    errorCode.value = page.error_code ?? null;
    errorMessage.value =
      page.semantic_status === "degraded"
        ? "语义引擎暂不可用，当前显示字面结果。"
        : null;
  };

  const resolveSearchFn = (): SemanticSearchFn | null => {
    if (options.search !== undefined) return options.search;
    const remoteApi = options.api;
    if (remoteApi === undefined) return null;
    return (q, opts) => remoteApi.remoteSemanticSearch(q, opts);
  };

  const buildSearchOptions = (signal: AbortSignal): RemoteSemanticSearchOptions => {
    const searchOptions: RemoteSemanticSearchOptions = { signal };
    if (options.limit !== undefined) searchOptions.limit = options.limit;
    const account = options.sourceAccountId.value;
    if (account !== null && account !== "") searchOptions.sourceAccountId = account;
    if (options.conversationIds.value.length > 0) {
      searchOptions.conversationIds = options.conversationIds.value.slice(0, MAX_CONVERSATION_FILTERS);
    }
    if (options.dateFrom.value !== null) searchOptions.dateFrom = options.dateFrom.value;
    if (options.dateTo.value !== null) searchOptions.dateTo = options.dateTo.value;
    return searchOptions;
  };

  const execute = async (trimmedQuery: string, forceExplicit: boolean): Promise<void> => {
    cancelInFlight();
    const seq = ++requestSeq;

    if (!options.enabled.value || trimmedQuery === "" || (!forceExplicit && trimmedQuery.length < MIN_AUTO_QUERY_LENGTH)) {
      activeQuery.value = "";
      lastDispatchedKey = null;
      if (trimmedQuery === "") {
        explicitTriggered.value = false;
      }
      resetResults();
      return;
    }

    const runSearch = resolveSearchFn();
    if (runSearch === null) return;

    activeQuery.value = trimmedQuery;
    explicitTriggered.value = forceExplicit;
    lastDispatchedKey = buildDispatchKey(trimmedQuery, forceExplicit);
    loading.value = true;
    errorCode.value = null;
    errorMessage.value = null;

    const currentController = new AbortController();
    controller = currentController;
    const searchOptions = buildSearchOptions(currentController.signal);

    try {
      const page = await runSearch(trimmedQuery, searchOptions);
      if (seq !== requestSeq || currentController.signal.aborted) return;
      applyPage(page);
    } catch (error: unknown) {
      if (seq !== requestSeq || currentController.signal.aborted || isMediaCancellation(error)) {
        return;
      }
      const mapped = fallbackSemanticError(error);
      rawHits.value = [];
      semanticStatus.value = mapped.code === "SEMANTIC_DISABLED" ? "disabled" : "degraded";
      errorCode.value = mapped.code;
      errorMessage.value = mapped.message;
    } finally {
      if (seq === requestSeq) {
        loading.value = false;
        if (controller === currentController) {
          controller = null;
        }
      }
    }
  };

  const scheduleFromQuery = (forceImmediate = false, allowDedupe = false): void => {
    const trimmed = options.query.value.trim();

    if (!options.enabled.value || trimmed === "") {
      clearTimeout(debounceTimer);
      cancelInFlight();
      requestSeq += 1;
      activeQuery.value = "";
      lastDispatchedKey = null;
      if (trimmed === "") {
        explicitTriggered.value = false;
      }
      resetResults();
      return;
    }

    if (!forceImmediate && trimmed.length < MIN_AUTO_QUERY_LENGTH) {
      clearTimeout(debounceTimer);
      cancelInFlight();
      requestSeq += 1;
      activeQuery.value = "";
      lastDispatchedKey = null;
      explicitTriggered.value = false;
      resetResults();
      return;
    }

    const nextKey = buildDispatchKey(trimmed, forceImmediate);
    if (allowDedupe && lastDispatchedKey === nextKey && activeQuery.value === trimmed) {
      return;
    }

    clearTimeout(debounceTimer);
    cancelInFlight();
    requestSeq += 1;
    activeQuery.value = "";
    lastDispatchedKey = null;
    resetResults();

    if (forceImmediate) {
      void execute(trimmed, true);
      return;
    }

    debounceTimer = setTimeout(() => {
      void execute(trimmed, false);
    }, debounceMs);
  };

  watch(options.query, () => {
    lastDispatchedKey = null;
    explicitTriggered.value = false;
    scheduleFromQuery(false, false);
  });

  watch(
    [
      options.enabled,
      options.sourceAccountId,
      () => options.conversationIds.value.join("\0"),
      options.dateFrom,
      options.dateTo,
    ],
    () => {
      const trimmed = options.query.value.trim();
      if (!options.enabled.value || trimmed === "") {
        clearTimeout(debounceTimer);
        cancelInFlight();
        requestSeq += 1;
        activeQuery.value = "";
        lastDispatchedKey = null;
        if (trimmed === "") {
          explicitTriggered.value = false;
        }
        resetResults();
        return;
      }
      scheduleFromQuery(explicitTriggered.value, true);
    },
    { immediate: true },
  );

  onScopeDispose(() => {
    clearTimeout(debounceTimer);
    debounceTimer = undefined;
    requestSeq += 1;
    cancelInFlight();
  }, true);

  const merged = computed(() =>
    mergeLiteralAndSemanticHits(
      options.literalHits.value,
      rawHits.value,
      options.sourceAccountId.value,
    ),
  );

  const dualHitKeys = computed(() => merged.value.dualHitMessageIds);
  const supplementHits = computed(() => merged.value.supplementHits);

  const uiState = computed<SemanticUiState>(() => {
    if (!options.enabled.value || activeQuery.value === "") return "off";
    if (activeQuery.value.length < MIN_AUTO_QUERY_LENGTH && !explicitTriggered.value) {
      return "off";
    }
    if (loading.value) return "loading";
    if (semanticStatus.value === "disabled") return "off";
    if (errorMessage.value !== null || semanticStatus.value === "degraded") {
      return "degraded";
    }
    if (
      options.literalHits.value.length === 0 &&
      !options.literalLoading.value &&
      supplementHits.value.length > 0
    ) {
      return "literal_zero";
    }
    if (semanticStatus.value === "building" || semanticStatus.value === "model_downloading") {
      return "building";
    }
    if (
      rawHits.value.length > 0 &&
      supplementHits.value.length === 0 &&
      dualHitKeys.value.size > 0
    ) {
      return "all_overlap";
    }
    if (rawHits.value.length === 0) return "empty";
    return "ready";
  });

  const retry = (): void => {
    const trimmed = options.query.value.trim();
    if (!options.enabled.value || trimmed === "") return;
    clearTimeout(debounceTimer);
    lastDispatchedKey = null;
    void execute(trimmed, explicitTriggered.value || trimmed.length < MIN_AUTO_QUERY_LENGTH);
  };

  const triggerNow = (): void => {
    const trimmed = options.query.value.trim();
    if (!options.enabled.value || trimmed === "") return;
    clearTimeout(debounceTimer);
    lastDispatchedKey = null;
    void execute(trimmed, true);
  };

  return {
    uiState,
    dualHitKeys,
    supplementHits,
    semanticStatus,
    indexedRatio,
    coveredUntil,
    elapsedMs,
    errorCode,
    errorMessage,
    loading,
    explicitSubmitted: explicitTriggered,
    retry,
    triggerNow,
  };
};

export interface UseSemanticAnchorJumpReturn {
  pauseAutoPagination: Ref<boolean>;
  jumpToSection: (scrollContainer: HTMLElement | null) => void;
  cancelJump: () => void;
}

const ANCHOR_JUMP_FALLBACK_MS = 1400;

export const useSemanticAnchorJump = (): UseSemanticAnchorJumpReturn => {
  const pauseAutoPagination = ref(false);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let detachListeners: (() => void) | null = null;

  const cancelJump = (): void => {
    pauseAutoPagination.value = false;
    clearTimeout(timer);
    timer = undefined;
    detachListeners?.();
    detachListeners = null;
  };

  const jumpToSection = (scrollContainer: HTMLElement | null): void => {
    const target =
      scrollContainer?.querySelector<HTMLElement>("#semantic-results-section") ??
      globalThis.document.getElementById("semantic-results-section");
    if (target === null) return;

    cancelJump();
    pauseAutoPagination.value = true;
    timer = setTimeout(cancelJump, ANCHOR_JUMP_FALLBACK_MS);

    const prefersReducedMotion =
      typeof globalThis.matchMedia === "function" &&
      globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({
      behavior: prefersReducedMotion ? "auto" : "smooth",
      block: "start",
    });

    if (scrollContainer !== null) {
      let lastTop = scrollContainer.scrollTop;
      let settled = false;
      const startedAt = Date.now();
      const onWheel = (): void => cancelJump();
      const onTouchStart = (): void => cancelJump();
      const onScroll = (): void => {
        const currentTop = scrollContainer.scrollTop;
        const elapsed = Date.now() - startedAt;
        if (elapsed > 120 && (currentTop < lastTop - 4 || currentTop <= 16)) {
          cancelJump();
          return;
        }
        lastTop = currentTop;
        const rootRect = scrollContainer.getBoundingClientRect();
        const targetRect = target.getBoundingClientRect();
        if (targetRect.top <= rootRect.bottom + 200) {
          settled = true;
        } else if (settled && targetRect.top > rootRect.bottom + 320) {
          cancelJump();
        }
      };
      scrollContainer.addEventListener("wheel", onWheel, { passive: true });
      scrollContainer.addEventListener("touchstart", onTouchStart, { passive: true });
      scrollContainer.addEventListener("scroll", onScroll, { passive: true });
      detachListeners = () => {
        scrollContainer.removeEventListener("wheel", onWheel);
        scrollContainer.removeEventListener("touchstart", onTouchStart);
        scrollContainer.removeEventListener("scroll", onScroll);
      };
    }
  };

  onScopeDispose(cancelJump, true);

  return {
    pauseAutoPagination,
    jumpToSection,
    cancelJump,
  };
};
