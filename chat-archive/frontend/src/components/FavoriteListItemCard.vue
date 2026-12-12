<script setup lang="ts">
import type { FavoriteSummary } from "@/api/archiveApi";
import { formatConversationListTime } from "@/utils/time";

defineProps<{
  item: FavoriteSummary;
  selected: boolean;
  selectionMode: boolean;
  checked: boolean;
  selectedTag: string | null;
}>();

const emit = defineEmits<{
  open: [id: string];
  toggleSelect: [id: string];
}>();
</script>

<template>
  <li class="fav-item-row">
    <label
      v-if="selectionMode"
      class="fav-select-check"
    >
      <input
        type="checkbox"
        :checked="checked"
        :aria-label="`选择收藏：${item.type_label}`"
        @change="emit('toggleSelect', item.id)"
      >
    </label>
    <button
      type="button"
      data-feedback-action="打开收藏条目"
      class="fav-item-card"
      :class="{ 'is-selected': selected }"
      :aria-current="selected ? 'true' : undefined"
      @click="emit('open', item.id)"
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
      <div
        v-if="(item.tags?.length ?? 0) > 0"
        class="fav-item-tags"
      >
        <span
          v-for="tag in (item.tags ?? []).slice(0, 3)"
          :key="tag"
          class="fav-tag-pill"
          :class="{ 'is-active': selectedTag === tag }"
        ># <span data-feedback-mask="message-preview">{{ tag }}</span></span>
        <span
          v-if="(item.tags?.length ?? 0) > 3"
          class="fav-tag-more"
        >+{{ (item.tags?.length ?? 0) - 3 }}</span>
      </div>
    </button>
  </li>
</template>
