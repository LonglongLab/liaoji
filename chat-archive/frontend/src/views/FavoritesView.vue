<script setup lang="ts">
import { RefreshCw, Search, X } from "@lucide/vue";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/vue-query";
import { computed, provide, ref, toRef, watch } from "vue";
import { useRouter } from "vue-router";

import type { FavoriteCategory, FavoriteSummary } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import AppShell from "@/components/AppShell.vue";
import FavoriteDetailPane from "@/components/FavoriteDetailPane.vue";
import FavoritePreloadPanel from "@/components/FavoritePreloadPanel.vue";
import FavoriteSelectionDock from "@/components/FavoriteSelectionDock.vue";
import RemoteUnconfiguredCard from "@/components/RemoteUnconfiguredCard.vue";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { useDebouncedTrimmed } from "@/composables/useDebouncedValue";
import { useHistoryLayer } from "@/composables/useHistoryLayer";
import { useWorkspaceModuleScope } from "@/composables/workspaceModules";
import {
  EMPTY_FAVORITE_LIST_PAGE,
  FAVORITE_CATEGORIES,
  favoriteListEmptyCopy,
  favoriteSourceNotice,
} from "@/lib/favorites";
import { downloadBlob } from "@/lib/filePreview/download";
import { workspaceKey } from "@/lib/workspaceContext";
import { useOnboardingStore } from "@/stores/onboarding";
import "@/styles/favorites.css";
import { apiErrorMessage } from "@/utils/errors";
import { formatConversationListTime } from "@/utils/time";

const props = withDefaults(defineProps<{ mode?: "local" | "remote" }>(), { mode: "local" });
const isRemote = computed(() => props.mode === "remote");
provide(workspaceKey, props.mode);

const api = useArchiveApi();
const queryClient = useQueryClient();
const router = useRouter();
const onboarding = useOnboardingStore();
const workspace = useWorkspaceModuleScope(toRef(props, "mode"));

const accountId = computed(() =>
  isRemote.value ? workspace.accountId.value : (onboarding.selectedAccount?.id ?? onboarding.selectedSourceId),
);
const accountName = computed(() =>
  isRemote.value ? workspace.accountName.value : onboarding.selectedAccount?.display_name,
);
const emptyListCopy = computed(() =>
  favoriteListEmptyCopy({
    uncachedOnly: uncachedOnly.value,
    filtered: debouncedQuery.value !== "" || selectedCategory.value !== "all",
    isRemote: isRemote.value,
  }),
);

const selectedCategory = ref<FavoriteCategory | "all">("all");
const uncachedOnly = ref(false);
const searchInput = ref("");
const debouncedQuery = useDebouncedTrimmed(searchInput, 220);

const detailLayer = useHistoryLayer("favorite");
const selectedId = ref<string | null>(detailLayer.value);
const selectionMode = ref(false);
const selectedIds = ref<string[]>([]);

const refreshing = ref(false);
const refreshMessage = ref<string | null>(null);
const refreshError = ref<string | null>(null);
const exporting = ref(false);
const exportError = ref<string | null>(null);
const fetchingArticle = ref(false);
const articleError = ref<string | null>(null);

const listQuery = useInfiniteQuery({
  queryKey: computed(
    () => [
      "favorites",
      props.mode,
      workspace.archiveId.value,
      accountId.value,
      selectedCategory.value,
      !isRemote.value && uncachedOnly.value ? "uncached" : "all",
      debouncedQuery.value,
    ] as const,
  ),
  enabled: computed(() =>
    isRemote.value
      ? workspace.remoteEnabled.value && typeof api.listRemoteFavorites === "function"
      : accountId.value !== null && typeof api.listFavorites === "function",
  ),
  initialPageParam: undefined as string | undefined,
  queryFn: ({ pageParam, signal }) => {
    const common = {
      category: selectedCategory.value === "all" ? null : selectedCategory.value,
      q: debouncedQuery.value,
      ...(pageParam === undefined ? {} : { cursor: pageParam }),
      limit: 50,
      signal,
    };
    if (isRemote.value) {
      return api.listRemoteFavorites === undefined
        ? Promise.resolve(EMPTY_FAVORITE_LIST_PAGE)
        : api.listRemoteFavorites({ ...common, sourceAccountId: accountId.value });
    }
    const id = accountId.value;
    if (id === null || api.listFavorites === undefined) return Promise.resolve(EMPTY_FAVORITE_LIST_PAGE);
    return api.listFavorites(id, {
      ...common,
      ...(uncachedOnly.value ? { cacheState: "uncached" as const } : {}),
    });
  },
  getNextPageParam: (lastPage) => (lastPage.has_more ? (lastPage.next_cursor ?? undefined) : undefined),
});

const firstPage = computed(() => listQuery.data.value?.pages[0] ?? null);
const items = computed<FavoriteSummary[]>(() =>
  (listQuery.data.value?.pages ?? []).flatMap((page) => page.items),
);
const totalCount = computed(() => firstPage.value?.total_count ?? 0);
const uncachedItemCount = computed(() => firstPage.value?.uncached_item_count ?? 0);
const uncachedAttachmentCount = computed(() => firstPage.value?.uncached_attachment_count ?? 0);
const categoryCounts = computed<Record<string, number>>(() => firstPage.value?.category_counts ?? {});
const sourceState = computed(() => firstPage.value?.source_state ?? "ready");
const sourceNotice = computed(() =>
  favoriteSourceNotice(sourceState.value, firstPage.value?.last_error_code ?? null, props.mode),
);
const listErrorText = computed(() =>
  listQuery.error.value === null ? null : apiErrorMessage(listQuery.error.value, "暂时无法读取微信收藏列表。"),
);

// 桌面端默认自动选中第一条；H5 端保持列表态，点条目压入 `?favorite=<id>` 支持系统返回。
watch(
  () => detailLayer.value,
  (layerId) => {
    if (layerId !== null) {
      selectedId.value = layerId;
    }
  },
);

watch(
  [items, () => detailLayer.value],
  ([list, layerId]) => {
    if (layerId !== null) {
      selectedId.value = layerId;
      return;
    }
    if (list.length === 0) {
      selectedId.value = null;
      return;
    }
    const stillVisible = selectedId.value !== null && list.some((row) => row.id === selectedId.value);
    if (!stillVisible) {
      selectedId.value = list[0]?.id ?? null;
    }
  },
  { immediate: true },
);

watch(accountId, () => {
  if (detailLayer.value !== null) {
    detailLayer.close();
  }
  selectedId.value = null;
  selectedIds.value = [];
  selectionMode.value = false;
  uncachedOnly.value = false;
  refreshMessage.value = null;
  refreshError.value = null;
  articleError.value = null;
});

const onPreloadUpdated = (): void => {
  void queryClient.invalidateQueries({ queryKey: ["favorites", "local"] });
  void queryClient.invalidateQueries({ queryKey: ["favorite-detail", "local"] });
};

const detailQuery = useQuery({
  queryKey: computed(
    () => ["favorite-detail", props.mode, workspace.archiveId.value, accountId.value, selectedId.value] as const,
  ),
  enabled: computed(() =>
    isRemote.value
      ? workspace.remoteEnabled.value && selectedId.value !== null && typeof api.getRemoteFavorite === "function"
      : accountId.value !== null && selectedId.value !== null && typeof api.getFavorite === "function",
  ),
  queryFn: ({ signal }) => {
    const fav = selectedId.value;
    if (fav === null) return Promise.reject(new Error("收藏详情接口不可用"));
    if (isRemote.value) {
      if (api.getRemoteFavorite === undefined) return Promise.reject(new Error("收藏详情接口不可用"));
      return api.getRemoteFavorite(fav, { sourceAccountId: accountId.value, signal });
    }
    const acc = accountId.value;
    if (acc === null || api.getFavorite === undefined) return Promise.reject(new Error("收藏详情接口不可用"));
    return api.getFavorite(fav, acc, { signal });
  },
});

const detailErrorText = computed(() =>
  detailQuery.error.value === null
    ? null
    : apiErrorMessage(detailQuery.error.value, "暂时无法加载该条收藏详情。"),
);

const chipCount = (id: FavoriteCategory | "all"): number => {
  if (id === "all") return totalCount.value;
  return categoryCounts.value[id] ?? 0;
};

const openFavorite = (id: string): void => {
  if (selectionMode.value) {
    toggleSelectItem(id);
    return;
  }
  articleError.value = null;
  selectedId.value = id;
  detailLayer.open(id);
};

const closeMobileDetail = (): void => {
  detailLayer.close();
};

const toggleSelectionMode = (): void => {
  selectionMode.value = !selectionMode.value;
  if (!selectionMode.value) selectedIds.value = [];
};

const allVisibleSelected = computed(
  () => items.value.length > 0 && items.value.every((row) => selectedIds.value.includes(row.id)),
);
const toggleSelectAll = (): void => {
  selectedIds.value = allVisibleSelected.value ? [] : items.value.map((row) => row.id);
};
const toggleSelectItem = (id: string): void => {
  if (selectedIds.value.includes(id)) {
    selectedIds.value = selectedIds.value.filter((item) => item !== id);
  } else {
    selectedIds.value = [...selectedIds.value, id];
  }
};

const onRefresh = async (): Promise<void> => {
  const acc = accountId.value;
  if (acc === null || refreshing.value || api.refreshFavorites === undefined) return;
  refreshing.value = true;
  refreshError.value = null;
  refreshMessage.value = null;
  try {
    const result = await api.refreshFavorites(acc);
    await queryClient.invalidateQueries({ queryKey: ["favorites", "local"] });
    await queryClient.invalidateQueries({ queryKey: ["favorite-detail", "local"] });
    if (result.source_state === "ready") {
      refreshMessage.value =
        result.synced_count > 0
          ? `已同步 ${String(result.synced_count)} 条更新，当前共 ${String(result.total_count)} 条收藏。`
          : `已是最新，共 ${String(result.total_count)} 条收藏。`;
    }
  } catch (error) {
    refreshError.value = apiErrorMessage(error, "刷新微信收藏失败，请稍后重试。");
  } finally {
    refreshing.value = false;
  }
};

const runExport = async (favoriteIds: string[]): Promise<void> => {
  if (favoriteIds.length === 0 || exporting.value) return;
  const acc = accountId.value;
  exporting.value = true;
  exportError.value = null;
  try {
    let result;
    if (isRemote.value) {
      if (api.exportRemoteFavoritesMarkdown === undefined) return;
      result = await api.exportRemoteFavoritesMarkdown({ favoriteIds, includeMedia: false, sourceAccountId: acc });
    } else {
      if (acc === null || api.exportFavoritesMarkdown === undefined) return;
      result = await api.exportFavoritesMarkdown(acc, { favoriteIds, includeMedia: true });
    }
    downloadBlob(result.blob, result.filename);
    if (selectionMode.value) {
      selectionMode.value = false;
      selectedIds.value = [];
    }
  } catch (error) {
    exportError.value = apiErrorMessage(error, "导出 Markdown 失败，请稍后重试。");
  } finally {
    exporting.value = false;
  }
};

const onFetchArticle = async (favoriteId: string): Promise<void> => {
  const acc = accountId.value;
  if (isRemote.value || acc === null || fetchingArticle.value || api.fetchFavoriteArticleSnapshot === undefined) return;
  fetchingArticle.value = true;
  articleError.value = null;
  try {
    await api.fetchFavoriteArticleSnapshot(favoriteId, acc);
    await queryClient.invalidateQueries({ queryKey: ["favorite-detail", "local", workspace.archiveId.value, acc, favoriteId] });
    await queryClient.invalidateQueries({ queryKey: ["favorites", "local"] });
  } catch (error) {
    articleError.value = apiErrorMessage(error, "留存文章正文失败，请确认网络可用后重试。");
  } finally {
    fetchingArticle.value = false;
  }
};

const onJumpSource = (jump: { conversationId: string; messageId: string | null }): void => {
  const query: Record<string, string> = { conversation: jump.conversationId };
  if (isRemote.value && accountId.value !== null) {
    query.account = accountId.value;
  }
  if (jump.messageId !== null) {
    query.layer = "context";
    query.message = jump.messageId;
  }
  void router.push({ name: isRemote.value ? "remote-conversations" : "conversations", query });
};
</script>

<template>
  <AppShell
    variant="app"
    :account-name="accountName"
    :mode="mode"
  >
    <section
      v-if="isRemote && !workspace.remoteEnabled.value"
      class="remote-unconfigured-stage"
    >
      <RemoteUnconfiguredCard
        heading="远程微信收藏"
        summary="此设备尚未配置远程档案。完成一次性配对并同步后，即可在此阅读远程微信收藏。"
      />
    </section>

    <div
      v-else
      class="fav-layout"
      :class="{ 'is-mobile-detail': detailLayer.value !== null }"
    >
      <aside
        class="fav-list-pane"
        aria-label="收藏列表"
      >
        <header class="fav-list-head">
          <div class="fav-head-row">
            <div class="fav-head-title">
              <h1>微信收藏</h1>
              <span class="fav-total-count">{{ totalCount }} 条</span>
            </div>
            <div class="fav-head-actions">
              <AppAction
                data-feedback-action="切换收藏多选"
                variant="quiet"
                :disabled="items.length === 0"
                @click="toggleSelectionMode"
              >
                {{ selectionMode ? "完成" : "多选" }}
              </AppAction>
              <AppAction
                v-if="!isRemote"
                data-feedback-action="刷新微信收藏"
                variant="secondary"
                :disabled="accountId === null || refreshing"
                @click="onRefresh"
              >
                <RefreshCw
                  :size="14"
                  :stroke-width="1.9"
                  :class="{ 'fav-spin': refreshing }"
                  aria-hidden="true"
                />
                刷新
              </AppAction>
            </div>
          </div>

          <div class="fav-search-wrap">
            <Search
              class="fav-search-icon"
              :size="15"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <input
              v-model="searchInput"
              class="fav-search-input"
              type="search"
              placeholder="搜索标题、正文、来源或链接…"
              aria-label="搜索微信收藏"
            >
            <button
              v-if="searchInput !== ''"
              type="button"
              class="fav-search-clear"
              aria-label="清空收藏搜索"
              @click="searchInput = ''"
            >
              <X
                :size="14"
                :stroke-width="2"
                aria-hidden="true"
              />
            </button>
          </div>

          <div
            class="fav-chips"
            role="tablist"
            aria-label="按收藏类型筛选"
          >
            <button
              v-for="cat in FAVORITE_CATEGORIES"
              :key="cat.id"
              type="button"
              role="tab"
              class="fav-chip"
              :class="{ 'is-active': selectedCategory === cat.id }"
              :aria-selected="selectedCategory === cat.id ? 'true' : 'false'"
              @click="selectedCategory = cat.id"
            >
              <span>{{ cat.label }}</span>
              <span
                v-if="chipCount(cat.id) > 0"
                class="fav-chip-count"
              >{{ chipCount(cat.id) }}</span>
            </button>
          </div>

          <FavoritePreloadPanel
            v-if="!isRemote"
            :account-id="accountId"
            :uncached-item-count="uncachedItemCount"
            :uncached-attachment-count="uncachedAttachmentCount"
            :uncached-only="uncachedOnly"
            @update:uncached-only="uncachedOnly = $event"
            @updated="onPreloadUpdated"
          />
        </header>

        <div class="fav-list-scroll">
          <div
            v-if="refreshMessage !== null"
            class="fav-notice-wrap"
          >
            <AppNotice
              tone="safe"
              layout="bar"
              dismissible
              @dismiss="refreshMessage = null"
            >
              {{ refreshMessage }}
            </AppNotice>
          </div>

          <div
            v-if="refreshError !== null || exportError !== null"
            class="fav-notice-wrap"
          >
            <AppNotice
              tone="danger"
              layout="bar"
              dismissible
              @dismiss="
                refreshError = null;
                exportError = null;
              "
            >
              {{ refreshError ?? exportError }}
            </AppNotice>
          </div>

          <div
            v-if="sourceNotice !== null"
            class="fav-notice-wrap"
          >
            <AppNotice
              :tone="sourceNotice.tone"
              :title="sourceNotice.title"
              :reportable="sourceNotice.reportable"
            >
              {{ sourceNotice.body }}
            </AppNotice>
          </div>

          <div
            v-if="listErrorText !== null"
            class="fav-notice-wrap"
          >
            <AppNotice
              tone="danger"
              title="收藏列表加载失败"
            >
              {{ listErrorText }}
              <template #actions>
                <AppAction
                  variant="secondary"
                  @click="listQuery.refetch()"
                >
                  重试
                </AppAction>
              </template>
            </AppNotice>
          </div>

          <div
            v-if="listQuery.isLoading.value && items.length === 0"
            class="fav-empty-list"
            role="status"
          >
            {{ isRemote ? "正在读取远程微信收藏…" : "正在读取本地微信收藏…" }}
          </div>

          <div
            v-else-if="items.length === 0 && sourceState === 'ready' && listErrorText === null"
            class="fav-empty-list"
          >
            <strong>{{ emptyListCopy.title }}</strong>
            <small>{{ emptyListCopy.subtitle }}</small>
          </div>

          <ul
            v-else
            class="fav-items"
          >
            <li
              v-for="item in items"
              :key="item.id"
              class="fav-item-row"
            >
              <label
                v-if="selectionMode"
                class="fav-select-check"
              >
                <input
                  type="checkbox"
                  :checked="selectedIds.includes(item.id)"
                  :aria-label="`选择收藏：${item.type_label}`"
                  @change="toggleSelectItem(item.id)"
                >
              </label>
              <button
                type="button"
                data-feedback-action="打开收藏条目"
                class="fav-item-card"
                :class="{ 'is-selected': selectedId === item.id }"
                :aria-current="selectedId === item.id ? 'true' : undefined"
                @click="openFavorite(item.id)"
              >
                <div class="fav-item-top">
                  <span class="fav-type-pill">{{ item.type_label }}</span>
                  <span class="fav-item-time">{{ formatConversationListTime(item.favorited_at) }}</span>
                </div>
                <div
                  class="fav-item-title"
                  data-feedback-mask="message-preview"
                >
                  {{ item.title }}
                </div>
                <div
                  v-if="item.summary !== '' && item.summary !== item.title"
                  class="fav-item-summary"
                  data-feedback-mask="message-preview"
                >
                  {{ item.summary }}
                </div>
                <div class="fav-item-meta">
                  <span
                    v-if="item.source_display_name"
                    data-feedback-mask="conversation-name"
                  >{{ item.source_display_name }}</span>
                  <span
                    v-if="item.has_article_snapshot"
                    class="fav-meta-badge is-safe"
                  >正文已留存</span>
                  <span
                    v-if="item.uncached_attachment_count > 0"
                    class="fav-meta-badge is-warn"
                  >未缓存 {{ item.uncached_attachment_count }}</span>
                  <span
                    v-if="item.source_deleted"
                    class="fav-meta-badge"
                  >已保留副本</span>
                </div>
              </button>
            </li>
          </ul>

          <div
            v-if="listQuery.hasNextPage.value"
            class="fav-load-more"
          >
            <AppAction
              variant="secondary"
              :loading="listQuery.isFetchingNextPage.value"
              @click="listQuery.fetchNextPage()"
            >
              加载更多
            </AppAction>
          </div>
        </div>

        <FavoriteSelectionDock
          v-if="selectionMode"
          :selected-count="selectedIds.length"
          :has-visible-items="items.length > 0"
          :all-visible-selected="allVisibleSelected"
          :exporting="exporting"
          @toggle-select-all="toggleSelectAll"
          @cancel="toggleSelectionMode"
          @export="runExport(selectedIds)"
        />
      </aside>

      <FavoriteDetailPane
        :api="api"
        :account-id="accountId ?? ''"
        :detail="detailQuery.data.value ?? null"
        :loading="detailQuery.isLoading.value"
        :error-text="detailErrorText"
        :exporting="exporting"
        :fetching-article="fetchingArticle"
        :article-error-text="articleError"
        :mode="mode"
        @back="closeMobileDetail"
        @jump-source="onJumpSource"
        @export-single="(id) => runExport([id])"
        @fetch-article="onFetchArticle"
        @retry-detail="detailQuery.refetch()"
      />
    </div>
  </AppShell>
</template>
