<script setup lang="ts">
import { Bookmark } from "@lucide/vue";
import { useQuery } from "@tanstack/vue-query";
import { computed } from "vue";
import { useRouter } from "vue-router";

import type { FavoriteSemanticHit, FavoriteSummary } from "@/api/archiveApi";
import { useArchiveApi } from "@/api/injection";
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import type { SearchSourceScope } from "@/lib/favorites";
import { apiErrorMessage } from "@/utils/errors";
import { formatConversationListTime } from "@/utils/time";

interface MergedFavoriteHit {
  readonly id: string;
  readonly typeLabel: string;
  readonly title: string;
  readonly snippet: string;
  readonly sourceDisplayName: string | null;
  readonly favoritedAt: number;
  readonly matchBadge: "dual" | "semantic" | null;
  readonly tags: readonly string[];
}

const props = defineProps<{
  mode: "local" | "remote";
  accountId: string | null;
  query: string;
  scope: SearchSourceScope;
  semanticEnabled: boolean;
  enabled: boolean;
}>();

const api = useArchiveApi();
const router = useRouter();

const trimmedQuery = computed(() => props.query.trim());
const active = computed(
  () =>
    props.enabled &&
    props.scope !== "messages" &&
    (props.scope === "favorites" || trimmedQuery.value !== ""),
);
const listLimit = computed(() => (props.scope === "favorites" ? 30 : 6));
const favoritesRoutePath = computed(() =>
  props.mode === "remote" ? "/remote/favorites" : "/favorites",
);

const literalQuery = useQuery({
  queryKey: computed(
    () =>
      [
        "global-search-favorites",
        props.mode,
        props.accountId,
        trimmedQuery.value,
        listLimit.value,
      ] as const,
  ),
  enabled: computed(() => {
    if (!active.value) return false;
    if (props.mode === "remote") return typeof api.listRemoteFavorites === "function";
    return props.accountId !== null && typeof api.listFavorites === "function";
  }),
  queryFn: ({ signal }) => {
    const q = trimmedQuery.value;
    if (props.mode === "remote") {
      if (api.listRemoteFavorites === undefined) return Promise.resolve(null);
      return api.listRemoteFavorites({
        sourceAccountId: props.accountId,
        q,
        limit: listLimit.value,
        signal,
      });
    }
    if (props.accountId === null || api.listFavorites === undefined) return Promise.resolve(null);
    return api.listFavorites(props.accountId, { q, limit: listLimit.value, signal });
  },
});

const semanticQuery = useQuery({
  queryKey: computed(
    () =>
      [
        "global-search-favorites-semantic",
        props.mode,
        props.accountId,
        trimmedQuery.value,
        listLimit.value,
      ] as const,
  ),
  enabled: computed(() => {
    if (!active.value || !props.semanticEnabled || trimmedQuery.value.length < 2) return false;
    if (props.mode === "remote") return typeof api.searchRemoteFavoritesSemantic === "function";
    return props.accountId !== null && typeof api.searchLocalFavoritesSemantic === "function";
  }),
  queryFn: ({ signal }) => {
    const q = trimmedQuery.value;
    if (props.mode === "remote") {
      if (api.searchRemoteFavoritesSemantic === undefined) return Promise.resolve(null);
      return api.searchRemoteFavoritesSemantic(q, {
        sourceAccountId: props.accountId,
        limit: listLimit.value,
        signal,
      });
    }
    if (props.accountId === null || api.searchLocalFavoritesSemantic === undefined) {
      return Promise.resolve(null);
    }
    return api.searchLocalFavoritesSemantic(props.accountId, q, {
      limit: listLimit.value,
      signal,
    });
  },
});

const mergedHits = computed<MergedFavoriteHit[]>(() => {
  const literalItems: readonly FavoriteSummary[] = literalQuery.data.value?.items ?? [];
  const semItems: readonly FavoriteSemanticHit[] = semanticQuery.data.value?.items ?? [];
  const semIdSet = new Set(semItems.map((item) => item.favorite_id));
  const literalIdSet = new Set(literalItems.map((item) => item.id));
  const results: MergedFavoriteHit[] = literalItems.map((item) => ({
    id: item.id,
    typeLabel: item.type_label,
    title: item.title,
    snippet: item.summary !== "" && item.summary !== item.title ? item.summary : "",
    sourceDisplayName: item.source_display_name,
    favoritedAt: item.favorited_at,
    matchBadge: semIdSet.has(item.id) ? "dual" : null,
    tags: item.tags ?? [],
  }));
  for (const hit of semItems) {
    if (literalIdSet.has(hit.favorite_id)) continue;
    results.push({
      id: hit.favorite_id,
      typeLabel: hit.type_label,
      title: hit.title,
      snippet: hit.snippet,
      sourceDisplayName: hit.source_display_name,
      favoritedAt: hit.favorited_at,
      matchBadge: "semantic",
      tags: hit.tags ?? [],
    });
  }
  return results;
});

const displayCountLabel = computed(() => {
  if (trimmedQuery.value === "") {
    const total = literalQuery.data.value?.total_count ?? mergedHits.value.length;
    return total > 0 ? `${String(total)} 条` : "";
  }
  const matched = mergedHits.value.length;
  if (matched === 0) return "";
  return literalQuery.data.value?.has_more === true ? `${String(matched)}+ 条` : `${String(matched)} 条`;
});
const literalErrorText = computed(() =>
  literalQuery.error.value === null
    ? null
    : apiErrorMessage(literalQuery.error.value, "暂时无法检索微信收藏。"),
);
const isLoading = computed(
  () =>
    (literalQuery.isLoading.value || semanticQuery.isLoading.value) &&
    mergedHits.value.length === 0 &&
    literalErrorText.value === null,
);
const visible = computed(
  () =>
    active.value &&
    (props.scope === "favorites" || isLoading.value || literalErrorText.value !== null || mergedHits.value.length > 0),
);

const openFavorite = (id: string): void => {
  void router.push({
    name: props.mode === "remote" ? "remote-favorites" : "favorites",
    query: { favorite: id },
  });
};
</script>

<template>
  <section
    v-if="visible"
    class="fav-search-section"
    data-testid="favorite-search-section"
    aria-label="微信收藏搜索结果"
  >
    <header class="fav-search-head">
      <div class="fav-search-title">
        <Bookmark
          :size="15"
          :stroke-width="1.9"
          aria-hidden="true"
        />
        <h2>微信收藏</h2>
        <span
          v-if="!isLoading && displayCountLabel !== ''"
          class="fav-search-count"
        >{{ displayCountLabel }}</span>
      </div>
      <AppAction
        variant="quiet"
        :to="favoritesRoutePath"
      >
        前往收藏页 ›
      </AppAction>
    </header>

    <p
      v-if="isLoading"
      class="fav-search-hint"
      role="status"
    >
      正在检索微信收藏…
    </p>

    <AppNotice
      v-else-if="literalErrorText !== null && mergedHits.length === 0"
      tone="danger"
      layout="inline"
    >
      {{ literalErrorText }}
      <template #actions>
        <AppAction
          variant="secondary"
          @click="literalQuery.refetch()"
        >
          重试
        </AppAction>
      </template>
    </AppNotice>

    <p
      v-else-if="mergedHits.length === 0"
      class="fav-search-hint"
      role="status"
    >
      {{
        trimmedQuery === ""
          ? "还没有已同步的微信收藏。"
          : "微信收藏里没有找到匹配条目。"
      }}
    </p>

    <ul
      v-else
      class="fav-search-list"
    >
      <li
        v-for="hit in mergedHits"
        :key="hit.id"
      >
        <button
          type="button"
          class="fav-search-card"
          data-feedback-action="从全局搜索打开收藏"
          @click="openFavorite(hit.id)"
        >
          <div class="fav-search-card-top">
            <span class="fav-search-pill">微信收藏 · {{ hit.typeLabel }}</span>
            <span
              v-if="hit.matchBadge === 'dual'"
              class="fav-search-badge is-dual"
            >字面+语义</span>
            <span
              v-else-if="hit.matchBadge === 'semantic'"
              class="fav-search-badge"
            >语义补充</span>
            <time class="fav-search-time">{{ formatConversationListTime(hit.favoritedAt) }}</time>
          </div>
          <div
            class="fav-search-card-title"
            data-feedback-mask="message-preview"
          >
            {{ hit.title }}
          </div>
          <p
            v-if="hit.snippet !== ''"
            class="fav-search-card-snippet"
            data-feedback-mask="message-preview"
          >
            {{ hit.snippet }}
          </p>
          <div
            v-if="hit.tags.length > 0"
            class="fav-search-tags"
          >
            <span
              v-for="tag in hit.tags.slice(0, 3)"
              :key="tag"
              class="fav-search-tag-pill"
            ># <span data-feedback-mask="message-preview">{{ tag }}</span></span>
            <span
              v-if="hit.tags.length > 3"
              class="fav-search-tag-more"
            >+{{ hit.tags.length - 3 }}</span>
          </div>
          <div
            v-if="hit.sourceDisplayName"
            class="fav-search-card-source"
          >
            来自：<span data-feedback-mask="conversation-name">{{ hit.sourceDisplayName }}</span>
          </div>
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.fav-search-section {
  margin-top: 1rem;
  padding-top: 0.875rem;
  border-top: 1px solid var(--rule);
}

.fav-search-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin-bottom: 0.5rem;
}

.fav-search-title {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  color: var(--ink, #1f1d1a);
}

.fav-search-title h2 {
  margin: 0;
  font-size: 0.9375rem;
  font-weight: 600;
}

.fav-search-count {
  font-size: 0.75rem;
  color: var(--ink-faint);
}

.fav-search-hint {
  margin: 0.375rem 0;
  font-size: 0.875rem;
  color: var(--ink-faint);
}

.fav-search-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 0.5rem;
}

.fav-search-card {
  width: 100%;
  text-align: left;
  border: 1px solid var(--rule);
  background: var(--paper);
  border-radius: 10px;
  padding: 0.65rem 0.8rem;
  cursor: pointer;
  display: grid;
  gap: 0.25rem;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.fav-search-card:hover {
  border-color: var(--accent, #137a3d);
  background: var(--surface, #fff);
}

.fav-search-card-top {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.75rem;
}

.fav-search-pill {
  background: var(--safe-bg, rgb(19 122 61 / 10%));
  color: var(--accent-ink, #137a3d);
  border-radius: 999px;
  padding: 0.1rem 0.5rem;
  font-weight: 500;
}

.fav-search-badge {
  background: var(--amber-bg);
  color: var(--amber-text);
  border-radius: 999px;
  padding: 0.1rem 0.45rem;
}

.fav-search-badge.is-dual {
  background: var(--safe-bg, rgb(19 122 61 / 14%));
  color: var(--accent-ink, #137a3d);
}

.fav-search-time {
  margin-left: auto;
  color: var(--ink-faint);
}

.fav-search-card-title {
  font-size: 0.9375rem;
  font-weight: 600;
  color: var(--ink, #1f1d1a);
}

.fav-search-card-snippet {
  margin: 0;
  font-size: 0.8125rem;
  color: var(--ink-soft);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.fav-search-card-source {
  font-size: 0.75rem;
  color: var(--ink-faint);
}

.fav-search-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
}

.fav-search-tag-pill {
  display: inline-flex;
  align-items: center;
  padding: 0.05rem 0.45rem;
  border: 1px solid var(--rule);
  border-radius: 999px;
  background: var(--surface, #fff);
  color: var(--ink-soft);
  font-size: 0.72rem;
}

.fav-search-tag-more {
  color: var(--ink-faint);
  font-size: 0.72rem;
}
</style>
