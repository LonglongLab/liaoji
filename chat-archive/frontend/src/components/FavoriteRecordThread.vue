<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";

import type { ArchiveApi, FavoriteAttachment } from "@/api/archiveApi";
import type { FavoriteRecordEntry } from "@/lib/favorites";
import { isWxgfAnimation, wxgfFirstFramePng } from "@/lib/wxgf/toBlob";

const props = withDefaults(
  defineProps<{
    api: ArchiveApi;
    accountId: string;
    favoriteId: string;
    records: FavoriteRecordEntry[];
    attachments: FavoriteAttachment[];
    mode?: "local" | "remote";
  }>(),
  { mode: "local" },
);

const emit = defineEmits<{
  openMedia: [attachmentId: string];
}>();

const imageUrls = ref<Record<string, string>>({});
let loadGen = 0;

const attachmentByDataId = computed(() => {
  const map = new Map<string, FavoriteAttachment>();
  for (const att of props.attachments) {
    if (att.data_id !== null && att.data_id !== "" && !map.has(att.data_id)) {
      map.set(att.data_id, att);
    }
  }
  return map;
});

const displayEntryText = (entry: FavoriteRecordEntry): string => {
  const raw = entry.text.trim();
  const normalized = raw.toLowerCase();
  if (normalized === "[image]") return "[图片]";
  if (normalized === "[video]") return "[视频]";
  if (normalized === "[voice]") return "[语音]";
  if (normalized === "[file]") return "[文件]";
  if (normalized === "[emoji]") return "[表情]";
  return raw;
};

const readyImageForEntry = (entry: FavoriteRecordEntry): FavoriteAttachment | null => {
  if (entry.dataId === null) return null;
  const att = attachmentByDataId.value.get(entry.dataId);
  if (att === undefined) return null;
  if ((att.kind !== "image" && att.kind !== "emoji") || att.cache_status !== "ready") return null;
  return att;
};

const recordRows = computed(() =>
  props.records.map((entry, index) => {
    const imageAtt = readyImageForEntry(entry);
    const text = displayEntryText(entry);
    const showText = imageAtt === null || (text !== "" && text !== "[图片]" && text !== "[表情]");
    return {
      key: `${String(index)}:${entry.dataId ?? ""}`,
      entry,
      imageAtt,
      text,
      showText,
    };
  }),
);

const revokeAll = (): void => {
  for (const url of Object.values(imageUrls.value)) {
    URL.revokeObjectURL(url);
  }
  imageUrls.value = {};
};

const hydrateImages = async (gen: number): Promise<void> => {
  const targets = new Map<string, FavoriteAttachment>();
  for (const entry of props.records) {
    const att = readyImageForEntry(entry);
    if (att !== null) targets.set(att.id, att);
  }
  await Promise.all(
    [...targets.values()].map(async (att) => {
      try {
        let blob: Blob | null = null;
        if (props.mode === "remote") {
          const blobId = att.thumb_blob_id ?? att.blob_id;
          if (blobId === null || blobId === undefined) return;
          const signed = await props.api.getRemoteAttachmentUrl(blobId);
          const res = await globalThis.fetch(signed.url);
          if (res.ok) blob = await res.blob();
        } else {
          const targetUrl = att.thumbnail_url ?? att.content_url;
          if (targetUrl !== null) {
            const fetcher = props.api.sameOriginFetch ?? globalThis.fetch.bind(globalThis);
            const res = await fetcher(targetUrl);
            if (res.ok) blob = await res.blob();
          } else if (props.api.getFavoriteAttachment !== undefined) {
            blob = await props.api.getFavoriteAttachment(props.favoriteId, att.id, props.accountId, {
              variant: att.has_thumbnail ? "thumbnail" : "original",
            });
          }
        }
        if (blob === null || gen !== loadGen) return;
        const displayBlob = isWxgfAnimation(blob) ? await wxgfFirstFramePng(blob) : blob;
        if (gen !== loadGen) return;
        imageUrls.value = { ...imageUrls.value, [att.id]: URL.createObjectURL(displayBlob) };
      } catch {
        // Ignore single broken preview so the rest of the chat record thread renders cleanly.
      }
    }),
  );
};

const attachmentReadinessKey = computed(() =>
  props.attachments
    .map((att) => `${att.id}:${att.cache_status}:${att.blob_id ?? ""}:${att.thumb_blob_id ?? ""}`)
    .join("|"),
);

watch(
  () => [props.favoriteId, props.records.length, attachmentReadinessKey.value] as const,
  () => {
    loadGen += 1;
    const gen = loadGen;
    revokeAll();
    if (props.records.length > 0) {
      void hydrateImages(gen);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  loadGen += 1;
  revokeAll();
});
</script>

<template>
  <section
    class="fav-record-thread"
    data-feedback-mask="message-body"
    aria-label="收藏的聊天记录"
  >
    <div class="fav-section-label">聊天记录（{{ records.length }} 条）</div>
    <div
      v-for="row in recordRows"
      :key="row.key"
      class="fav-record-entry"
    >
      <div class="fav-record-entry-head">
        <span class="fav-record-entry-sender">{{ row.entry.sender }}</span>
        <span v-if="row.entry.time">{{ row.entry.time }}</span>
      </div>
      <div
        v-if="row.showText"
        class="fav-record-entry-text"
      >
        {{ row.text }}
      </div>
      <button
        v-if="row.imageAtt !== null"
        type="button"
        class="fav-record-image-btn"
        :data-fav-record-att-id="row.imageAtt.id"
        :aria-label="`放大查看图片：${row.imageAtt.file_name ?? '聊天记录图片'}`"
        @click="emit('openMedia', row.imageAtt.id)"
      >
        <img
          v-if="imageUrls[row.imageAtt.id]"
          class="fav-record-image"
          :src="imageUrls[row.imageAtt.id]"
          :alt="row.imageAtt.file_name ?? '聊天记录图片'"
        >
        <span
          v-else
          class="fav-record-image-loading"
        >正在加载图片…</span>
      </button>
    </div>
  </section>
</template>
