<script setup lang="ts">
import { computed, useId } from "vue";

import type { SearchHit } from "@/api/archiveApi";
import FileIcon from "@/components/FileIcon.vue";
import MiddleFilename from "@/components/MiddleFilename.vue";
import SearchHitMediaPreview from "@/components/SearchHitMediaPreview.vue";
import { attachmentStatusWord } from "@/lib/attachmentStatus";
import {
  hitSenderName,
  hitSummary,
  hitVoiceDurationLabel,
  hitVoiceTranscript,
} from "@/lib/conversationSearchTabs";
import { formatFileSize } from "@/lib/fileKinds";
import { excerptAroundQuery, highlightParts } from "@/lib/highlight";
import { isSearchHitPreviewable } from "@/lib/searchHitMedia";
import { messageTypeIcon } from "@/lib/searchScopes";
import { formatSearchHitTime } from "@/utils/time";

/**
 * 搜索结果的一行——微信「文件管理」那一行：
 * 左边一个图标或缩略图，中间标题（关键词高亮）＋「发送人 ｜ 会话」，
 * 右边时间和大小。
 *
 * 会话内查找的文件页签与全局搜索页共用这一个组件（PSU-2.66）。两边只差
 * `conversationName`：在一条会话里查找时不必每行都重复那条会话的名字。
 */
const props = defineProps<{
  hit: SearchHit;
  query?: string;
  /** 给了就在副行印「发送人 ｜ 会话」；不给（会话内查找）只印发送人。 */
  conversationName?: string | undefined;
  dualSemanticHit?: boolean | undefined;
  loadAttachment?: ((attachmentId: string) => Promise<Blob>) | undefined;
  loadThumbnail?: ((attachmentId: string) => Promise<Blob>) | undefined;
}>();

const emit = defineEmits<{
  open: [hit: SearchHit];
  "open-media": [hit: SearchHit];
}>();

const titleId = useId();
const voiceTranscript = computed(() => hitVoiceTranscript(props.hit));
const voiceDurationLabel = computed(() => hitVoiceDurationLabel(props.hit));

/**
 * 标题：已转写的语音消息优先展示围绕首个命中词截取的机器转写文本；
 * 文件名优先用附件自己的名字；老归档只有摘要时剥掉「[文件] 」；
 * 其余消息用与别处同一份 `hitSummary`，不另立一套摘要口径。
 */
const title = computed(() => {
  if (voiceTranscript.value !== null) {
    return excerptAroundQuery(voiceTranscript.value.text, props.query, 18);
  }
  const attached = props.hit.attachment_file_name ?? "";
  if (attached !== "") return attached;
  if (props.hit.message_type === "file") return props.hit.snippet.replace(/^\[文件\]\s*/, "");
  return hitSummary(props.hit);
});

const titleParts = computed(() => highlightParts(title.value, props.query));

const showsThumbnail = computed(() => isSearchHitPreviewable(props.hit));

/**
 * 纸张图标只给**真的是文件**的那些行。一条纯文本消息旁边印一张文件纸，
 * 读起来像它带了个附件——其余类型用与范围栏同一批线性图标。
 */
const showsFileIcon = computed(
  () =>
    voiceTranscript.value === null &&
    (props.hit.message_type === "file" || props.hit.attachment_file_name !== null),
);
const typeIcon = computed(() => messageTypeIcon(props.hit.message_type));

/**
 * 副行。单聊里会话名就是对方的名字，微信照印两遍——两遍里没有第二份信息，
 * 而归档里一半的命中都是单聊，所以相同就只印一遍。已转写语音把时长放在
 * 副行开头，主行专注展示可扫读的转写文本。
 */
const subLine = computed(() => {
  const sender = hitSenderName(props.hit);
  const conversation = props.conversationName;
  const base =
    conversation === undefined || conversation === "" || conversation === sender
      ? sender
      : `${sender} ｜ ${conversation}`;
  if (voiceTranscript.value !== null && voiceDurationLabel.value !== null) {
    return `${voiceDurationLabel.value} ｜ ${base}`;
  }
  return base;
});

/** 归档里没有记下大小时就不显示，不用「未知」占位。 */
const sizeText = computed(() => formatFileSize(props.hit.attachment_size));

/** 字节还没到本机时右上角那个词；正常态与说不清的状态都是 null。 */
const statusWord = computed(() =>
  props.hit.attachment_id == null || props.hit.attachment_content_available === true
    ? null
    : attachmentStatusWord(props.hit.attachment_cache_status),
);
</script>

<template>
  <div
    class="search-hit-row-wrap"
    :class="{ 'has-media': showsThumbnail }"
  >
    <!-- 图片与视频的缩略图与定位按钮同级排布，避免交互控件嵌套。 -->
    <SearchHitMediaPreview
      v-if="showsThumbnail"
      class="search-hit-row-thumb"
      :hit="hit"
      :load-attachment="loadAttachment"
      :load-thumbnail="loadThumbnail"
      @open-media="emit('open-media', hit)"
    />
    <button
      class="search-hit-row"
      type="button"
      aria-label="定位到聊天位置"
      :aria-describedby="titleId"
      @click="emit('open', hit)"
    >
      <FileIcon
        v-if="!showsThumbnail && showsFileIcon"
        :file-name="hit.attachment_file_name"
        size="lg"
      />
      <span
        v-else-if="!showsThumbnail && typeIcon !== null"
        class="search-hit-row-type"
        aria-hidden="true"
      >
        <component
          :is="typeIcon"
          :size="20"
          :stroke-width="1.7"
          aria-hidden="true"
        />
      </span>
      <span class="search-hit-row-main">
        <span
          :id="titleId"
          data-feedback-mask="message-preview"
          class="search-hit-row-title"
          :class="{ 'is-transcript': voiceTranscript !== null }"
        ><MiddleFilename
          v-if="showsFileIcon"
          :name="title"
          :query="query"
        /><template v-else><span
          v-if="voiceTranscript !== null"
          class="search-stt-tag"
          data-testid="search-hit-stt-badge"
        >机器转写</span><span
          v-if="voiceTranscript?.low_confidence"
          class="search-stt-tag search-stt-tag-low"
          data-testid="search-hit-stt-low-confidence"
        >可能有误</span><template
          v-for="(part, index) in titleParts"
          :key="`${String(index)}:${part.text}`"
        ><mark v-if="part.matched">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></template></span>
        <small
          data-feedback-mask="conversation-name"
          class="search-hit-row-sub"
        >{{ subLine }}</small>
      </span>
      <span class="search-hit-row-side">
        <span class="search-hit-row-when">
          <em
            v-if="statusWord !== null"
            class="search-hit-row-pending"
          >{{ statusWord }}</em>
          <time>{{ formatSearchHitTime(hit.created_at) }}</time>
        </span>
        <small v-if="sizeText !== null">{{ sizeText }}</small>
        <span
          v-if="dualSemanticHit === true"
          class="semantic-dual-badge"
          data-testid="semantic-dual-hit-badge"
          aria-label="字面与语义同时命中"
        >字面+语义</span>
      </span>
    </button>
  </div>
</template>
