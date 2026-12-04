<script setup lang="ts">
import { computed, useId } from "vue";

import type { SearchHit } from "@/api/archiveApi";
import AvatarBadge from "@/components/AvatarBadge.vue";
import EmoticonText from "@/components/EmoticonText.vue";
import SearchHitMediaPreview from "@/components/SearchHitMediaPreview.vue";
import {
  hitSenderName,
  hitSummary,
  hitTypeLabel,
  hitVoiceDurationLabel,
  hitVoiceTranscript,
} from "@/lib/conversationSearchTabs";
import { excerptAroundQuery, highlightParts, type HighlightPart } from "@/lib/highlight";
import { isSearchHitPreviewable } from "@/lib/searchHitMedia";
import { formatRelativeTime, formatSearchHitTime } from "@/utils/time";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  hit: SearchHit;
  conversationName?: string;
  compact?: boolean;
  query?: string;
  loadAttachment: ((attachmentId: string) => Promise<Blob>) | undefined;
  loadThumbnail?: ((attachmentId: string) => Promise<Blob>) | undefined;
}>();

const emit = defineEmits<{
  open: [hit: SearchHit];
  "open-media": [hit: SearchHit];
}>();

const summaryId = useId();
const voiceTranscript = computed(() => hitVoiceTranscript(props.hit));
const voiceDurationLabel = computed(() => hitVoiceDurationLabel(props.hit));
const summaryText = computed(() =>
  voiceTranscript.value !== null
    ? excerptAroundQuery(voiceTranscript.value.text, props.query, 18)
    : hitSummary(props.hit),
);
// 会话内查找按微信的排布：两行，图片和视频只留缩略图，不写「[图片]」和文件名。
const showsThumbnailOnly = computed(
  () => props.compact && isSearchHitPreviewable(props.hit),
);
const timeText = computed(() =>
  props.compact
    ? formatSearchHitTime(props.hit.created_at)
    : formatRelativeTime(props.hit.created_at),
);
const highlightedSummary = computed<HighlightPart[]>(() =>
  highlightParts(summaryText.value, props.query),
);
</script>

<template>
  <div
    class="search-hit-card-wrap"
    :class="{ 'is-compact': compact, 'has-media': isSearchHitPreviewable(props.hit) }"
  >
    <button
      v-bind="$attrs"
      class="search-hit-card"
      type="button"
      aria-label="定位到聊天位置"
      :aria-describedby="showsThumbnailOnly ? undefined : summaryId"
      :class="{ 'is-compact': compact, 'has-media': isSearchHitPreviewable(props.hit) }"
      @click="emit('open', hit)"
    >
      <div class="search-hit-card-main">
        <AvatarBadge
          :name="hitSenderName(hit)"
          :src="hit.sender_avatar_ref"
          :alt="`${hitSenderName(hit)}的头像`"
          size="sm"
        />
        <div class="search-hit-copy">
          <div class="search-hit-head panel-hit-head">
            <span class="search-hit-head-lead">
              <strong data-feedback-mask="conversation-name">{{ compact ? hitSenderName(hit) : (conversationName ?? hitSenderName(hit)) }}</strong>
              <span
                v-if="compact && voiceTranscript !== null && voiceDurationLabel !== null"
                class="search-hit-voice-duration"
              >· {{ voiceDurationLabel }}</span>
            </span>
            <time>{{ timeText }}</time>
          </div>
          <div
            v-if="!compact"
            class="search-hit-meta"
          >
            <span data-feedback-mask="sender-name">{{ hitSenderName(hit) }}</span>
            <span>· {{ voiceTranscript !== null && voiceDurationLabel !== null ? voiceDurationLabel : hitTypeLabel(hit) }}</span>
            <span v-if="hit.has_attachment">· 含附件</span>
          </div>
          <span
            v-if="!showsThumbnailOnly"
            :id="summaryId"
            data-feedback-mask="message-preview"
            class="search-hit-snippet panel-hit-body"
            :class="{ 'is-transcript': voiceTranscript !== null }"
          ><span
            v-if="voiceTranscript !== null"
            class="search-stt-tag"
            data-testid="search-hit-stt-badge"
          >机器转写</span><span
            v-if="voiceTranscript?.low_confidence"
            class="search-stt-tag search-stt-tag-low"
            data-testid="search-hit-stt-low-confidence"
          >可能有误</span><EmoticonText :parts="highlightedSummary" /></span>
        </div>
      </div>
      <span
        class="search-hit-locate"
      >
        定位到聊天位置
      </span>
    </button>
    <!-- 只给真的能预览的附件留位置：与定位按钮同级排布，避免交互控件嵌套。 -->
    <SearchHitMediaPreview
      v-if="isSearchHitPreviewable(hit)"
      :hit="hit"
      :load-attachment="loadAttachment"
      :load-thumbnail="loadThumbnail"
      @open-media="emit('open-media', hit)"
    />
  </div>
</template>
