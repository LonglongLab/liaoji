<script setup lang="ts">
import { computed } from "vue";

import ExportRecordBlock from "@/components/ExportRecordBlock.vue";
import MessageTypeRenderer from "@/components/MessageTypeRenderer.vue";
import type { MediaRequestOptions } from "@/lib/mediaRequests";
import {
  buildTranscriptRows,
  replyPreviewFor,
  senderNameLookup,
  type RenderMessage,
} from "@/lib/transcript";

/**
 * 选中的那几条消息，完整渲染成一份可以存盘的文档（PSU-2.168）。
 *
 * **不虚拟化**，这是它存在的全部理由。转录用 `@tanstack/vue-virtual`，DOM 里只有
 * 可视那十几行——选中的 80 条里有 60 条根本不在页面上，截屏截不到它们。
 *
 * 渲染走的是 App 自己那套 `MessageTypeRenderer`：这是「导出来的样式和页面一致」
 * 唯一靠得住的做法。另写一份模板——不管在前端还是后端——两份迟早分叉，而分叉时
 * 没有任何东西会变红。
 *
 * 挂在屏外但**必须挂在文档里**：不在文档里读到的计算样式全是默认值，
 * 收出来会是一张白纸。
 */
const props = withDefaults(
  defineProps<{
    messages: RenderMessage[];
    showSenderNames: boolean;
    /**
     * 字节**挂之前就解好了**，这里收的是一个从已解好的 Map 里取的函数。
     *
     * 组件内部是异步取图的，等「渲染完了」没有确定信号；先解好再挂，等的就只剩
     * 浏览器解码那一下，`waitForImages` 才等得出头。
     */
    loadAttachment: (attachmentId: string, options?: MediaRequestOptions) => Promise<Blob>;
    loadThumbnail?: ((attachmentId: string, options?: MediaRequestOptions) => Promise<Blob>) | undefined;
    /** 嵌套的聊天记录卡片是否摊开：HTML 收着，PDF / 图片摊开。 */
    expandRecords?: boolean;
    /** 静态多选导出时在气泡下方附带可折叠明细；应用内实时预览由弹窗查看，不再重复附带。 */
    inlineRecords?: boolean;
    highlightedId?: string | null;
    eagerMedia?: boolean;
  }>(),
  { loadThumbnail: undefined, expandRecords: false, inlineRecords: true, highlightedId: null, eagerMedia: true },
);

const emit = defineEmits<{
  "open-record": [messageId: string];
  "jump-to-reply": [messageId: string];
}>();

const rows = computed(() => buildTranscriptRows(props.messages));
const messagesById = computed(
  () => new Map(props.messages.map((message) => [message.id, message])),
);
const memberName = computed(() => senderNameLookup(props.messages));

/**
 * 引用的原消息**没被选中**时也照样画出引用条。
 *
 * `replyPreviewFor` 只从传进来的这批里找，找不到就返回 null——那时引用条不出现。
 * 这是既有行为，不在这里改：编一条没有依据的摘要比少一条引用糟得多。
 */
const replyPreview = (replyToId: string | null): ReturnType<typeof replyPreviewFor> =>
  replyPreviewFor(replyToId, messagesById.value);

const recordCard = (message: RenderMessage): NonNullable<RenderMessage["app_card"]> | null =>
  message.app_card?.kind === "merged_forward" ? message.app_card : null;
</script>

<template>
  <div class="export-doc-body">
    <div
      v-for="row in rows"
      :key="row.message.id"
      class="export-doc-row"
      :data-message-id="row.message.id"
    >
      <div
        v-if="row.dateLabel !== null"
        class="date-chip"
      >
        {{ row.dateLabel }}
      </div>
      <MessageTypeRenderer
        :message="row.message"
        :reply-preview="replyPreview(row.message.reply_to_id)"
        :highlighted="highlightedId === row.message.id"
        :show-sender-name="showSenderNames"
        :load-attachment="loadAttachment"
        :load-thumbnail="loadThumbnail"
        :resolve-attachment="undefined"
        :sticker-fetch-available="false"
        :member-name="memberName"
        :eager-media="eagerMedia"
        @open-record="emit('open-record', $event)"
        @jump-to-reply="emit('jump-to-reply', $event)"
      />
      <!-- 静态导出（多选 HTML / 长图）里点不开卡片，所以将明细附在下面；
           应用内导出预览已接入弹窗查看，传 inlineRecords=false 避免重复展示。 -->
      <ExportRecordBlock
        v-if="inlineRecords && recordCard(row.message) !== null"
        :card="recordCard(row.message)!"
        :expanded="expandRecords"
      />
    </div>
  </div>
</template>
