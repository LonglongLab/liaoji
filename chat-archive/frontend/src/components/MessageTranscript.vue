<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import { pruneMessageMeasurements } from "@/lib/messageWindow";
import Menu from "primevue/menu";
import Popover from "primevue/popover";
import type { MenuItem, MenuItemCommandEvent } from "primevue/menuitem";
import {
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardPaste,
  Copy,
  Download,
  FileText,
  Images,
  Info,
  ListChecks,
  MessageCircle,
  Plug,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
} from "@lucide/vue";
import { freezeShareMessages } from "@/lib/archiveFreshness";
import { useVirtualizer } from "@tanstack/vue-virtual";
import {
  computed,
  defineAsyncComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  watch,
  ref,
  shallowRef,
  useId,
  type ComponentPublicInstance,
  type Component,
} from "vue";
import { routerKey } from "vue-router";

import {
  ArchiveApiError,
  type AgentAccessStatus,
  type AttachmentSummary,
} from "@/api/archiveApi";
import { archiveApiKey } from "@/api/injection";
import ExportFormatSheet from "@/components/ExportFormatSheet.vue";
import MessageTypeRenderer from "@/components/MessageTypeRenderer.vue";
import ServerManagementFields from "@/components/ServerManagementFields.vue";
import type { ServerManagementHandle } from "@/components/serverManagement";
import ShareSheet from "@/components/ShareSheet.vue";
import TranscriptTouchActions from "@/components/TranscriptTouchActions.vue";
import TranscriptSelectionDock from "@/components/TranscriptSelectionDock.vue";
import TranscriptTaskSheet from "@/components/TranscriptTaskSheet.vue";
import ButtonProgress from "@/components/ui/ButtonProgress.vue";
import {
  formatAgentSelectionPrompt,
  hasSeenAiMcpGuide,
  isConversationAuthorized,
  markAiMcpGuideSeen,
  MAX_AI_SELECTION_MESSAGES,
  planGrantForConversation,
} from "@/lib/aiHandoff";
import {
  describeMissing,
  fetchBundle,
  packBundle,
  planBundle,
  BUNDLE_PROBE_PATH,
  type BundlePlan,
} from "@/lib/exportDocument/bundle";
import { exportFileBaseName } from "@/lib/exportDocument/document";
import type { ExportFormat } from "@/lib/exportDocument/format";
import {
  expectedInlineMedia,
  preloadAttachments,
  selectionCopyText,
} from "@/lib/exportDocument/payload";
import { useAutoDismiss } from "@/composables/useAutoDismiss";
import { useMarqueeSelect, type RowExtent } from "@/composables/useMarqueeSelect";
import { currentDocumentTheme, getThemeDefinition, type ThemeId } from "@/lib/theme";
import { downloadBlob } from "@/lib/filePreview/download";
import { useMessageSelectionStore } from "@/stores/messageSelection";
import { useCapabilityStore } from "@/stores/capabilities";
import { capabilityState } from "@/lib/capabilities";
import {
  currentOrigin,
  planShare,
  runShare,
  shareLink,
  type ShareExpiry,
  type ShareLoaders,
} from "@/lib/share/runShare";

const loadExportDocument = () => import("@/components/ExportDocument.vue");
const exportDocComp = shallowRef<Component | null>(null);
const FilePreviewViewer = defineAsyncComponent(() => import("@/components/FilePreviewViewer.vue"));
const MediaViewer = defineAsyncComponent(() => import("@/components/MediaViewer.vue"));
import { copyText } from "@/utils/clipboard";
import {
  buildTranscriptRows,
  replyPreviewFor,
  senderNameLookup,
  type RenderConversation,
  type RenderMessage,
  type TranscriptRow,
} from "@/lib/transcript";
import {
  distanceFromBottom,
  canScrollToLatestLocally,
  latestRevealDistance,
  FOLLOW_LATEST_THRESHOLD_PX,
  OLDER_MESSAGES_THRESHOLD_PX,
  shouldCompensateForItemResize,
  shouldShowScrollToBottom,
  transcriptAnchorScrollTop,
  shouldLoadNewerMessages,
  shouldLoadOlderMessages,
} from "@/lib/messageTranscriptScroll";

const props = withDefaults(defineProps<{
  accountId?: string | null;
  conversation: RenderConversation | null;
  rows: TranscriptRow[];
  messagesById: ReadonlyMap<string, RenderMessage>;
  loading: boolean;
  fetchingMore: boolean;
  hasMore: boolean;
  hasNewer?: boolean;
  fetchingNewer?: boolean;
  pagingError?: string | null;
  windowItems: RenderMessage[] | null;
  windowHasMore: boolean;
  windowFetchingMore: boolean;
  // 定位窗口往新的那一头（PSU-2.55）。缺省 false = 「这一头读完了」，
  // 那是一个不会摆出加载入口的、安全的缺省。
  windowHasNewer?: boolean;
  windowFetchingNewer?: boolean;
  highlightedId: string | null;
  /** 语义命中跳转后瞬态高亮的消息区间端点。 */
  anchorRange?: { startKey: string; endKey: string } | null;
  /** 从搜索命中跳入上下文时高亮的关键词，仅用于目标锚点消息。 */
  highlightQuery?: string | null;
  /** 接收关键词高亮的消息 id；缺省时跟随 `highlightedId`。 */
  highlightQueryMessageId?: string | null | undefined;
  errorText: string | null;
  searchReturnAvailable: boolean;
  infoOpen: boolean;
  latestLoading?: boolean;
  latestError?: string | null;
  activeMediaId?: string | null;
  activeFileId?: string | null;
  /**
   * 放大阅读 / 转账详情 / 红包详情那一层，形如 `<kind>:<消息>`（PSU-2.120）。
   * 与灯箱、文件预览同一套约定：这三层也铺满一屏，也该由路由说了算。
   */
  activeZoom?: string | null;
  loadAttachment: (attachmentId: string) => Promise<Blob>;
  // 图片气泡与大图占位用的缩略图加载器；这一端没有就不传（= 直接取原图）。
  loadThumbnail?: ((attachmentId: string) => Promise<Blob>) | undefined;
  /**
   * 把一条语音取成 mp3（PSU-2.178，只有本机端有）。压缩包导出用它；
   * 不传就原样取（远端的语音是同步上去的 wav）。
   */
  loadVoiceMp3?: ((attachmentId: string) => Promise<Blob>) | undefined;
  /**
   * 在线分享取字节用的加载器（PSU-2.185）：交出**存着的那份字节**，不解 wxgf、不转 mp3。
   * 远端归档里有同样内容时，远端在对象存储里直接复制，不必再传（PSU-2.184）；解码与
   * 转码后的字节远端永远没有。分享页自己解 wxgf。界面与压缩包仍用上面那几个解码的。
   * 不传就退回界面那一套（只是少了复制）。
   */
  shareLoaders?: ShareLoaders | undefined;
  sourceFreshness?: string | null;
  sourceRefreshAvailable?: boolean;
  sourceRefreshDisabled?: boolean;
  // `| undefined` 是给 exactOptionalPropertyTypes 的：withDefaults 里那个
  // 显式 undefined 缺省（= 功能关闭）才写得进来。
  resolveAttachment?: ((attachmentId: string) => Promise<AttachmentSummary>) | undefined;
  stickerFetchAvailable?: boolean;
  // 历史消息仍在导入(逆序流新→旧):滚到已加载的最早消息时,"没有更多"
  // 可能只是"还没导到",要如实告知而不是让边界看起来像档案的尽头。
  importActive?: boolean;
  // 「更多」菜单按端的能力开合：远端没有会话级搜索、会话信息与导出的端点，
  // 放一个点了没反应的入口就是假入口。缺省 true = 本地行为不变。
  searchAvailable?: boolean;
  infoAvailable?: boolean;
  exportAvailable?: boolean;
  // 缺省沿用「群聊才显示发送者名」；远端 is_group 可能未知，但名字是同步来的
  // 事实，强制显示比藏起来诚实。null = 没指定，按会话推。
  showSenderNames?: boolean | null;
}>(), {
  // Vue 对缺省的 boolean prop 会强转成 false，不是 undefined——这四个的
  // 缺省语义必须显式写出来，否则本地所有调用方一夜之间菜单被清空。
  searchAvailable: true,
  infoAvailable: true,
  exportAvailable: true,
  showSenderNames: null,
  accountId: null,
  windowHasNewer: false,
  windowFetchingNewer: false,
  anchorRange: null,
  highlightQuery: null,
  highlightQueryMessageId: undefined,
  activeMediaId: null,
  activeFileId: null,
  activeZoom: null,
  loadThumbnail: undefined,
  loadVoiceMp3: undefined,
  shareLoaders: undefined,
  sourceFreshness: null,
  sourceRefreshAvailable: false,
  sourceRefreshDisabled: false,
  latestLoading: false,
  latestError: null,
  hasNewer: false,
  fetchingNewer: false,
  pagingError: null,
  resolveAttachment: undefined,
});

const emit = defineEmits<{
  "jump-latest": [];
  /** 近尾本地平滑滚回最新（无需重新拉页）时通知上层退出 `layer=context` 与搜索回程。 */
  "reach-latest-locally": [];
  "refresh-source": [];
  "load-more": [];
  "load-newer": [];
  "retry-page": [];
  "load-more-window": [];
  "load-more-window-newer": [];
  "jump-to-reply": [messageId: string];
  "exit-window": [];
  "open-search": [];
  "open-info": [];
  "export": [];
  "open-media-layer": [attachmentId: string];
  "open-record": [messageId: string];
  "close-media-layer": [];
  "open-file-layer": [attachmentId: string];
  "close-file-layer": [];
  "open-zoom-layer": [zoom: string];
  "close-zoom-layer": [];
  "retry-attachment": [attachmentId: string];
  "enable-sticker-fetch": [];
  "return-to-search": [];
  /**
   * 现在真的画出来的那几条消息（虚拟窗口，含上下各 8 行 overscan）。
   *
   * 远程端据此只取这几条的发送者头像（PSU-2.124）；本机端的头像是稳定 URL、
   * 浏览器自己管缓存，**不监听也完全正确**。
   */
  "visible-change": [messageIds: readonly string[]];
  back: [];
}>();

const scrollRef = ref<HTMLElement | null>(null);
const windowScrollRef = ref<HTMLElement | null>(null);
const readWindowScroll = (): HTMLElement | null => windowScrollRef.value;
const windowRows = computed(() => buildTranscriptRows(props.windowItems ?? []));
const renderedRows = computed(() => props.windowItems === null ? props.rows : windowRows.value);
const anchorRangeIds = computed<ReadonlySet<string>>(() => {
  const range = props.anchorRange;
  if (range === null) return new Set<string>();
  const list = renderedRows.value;
  if (list.length === 0) return new Set<string>();
  const startIdx = list.findIndex((row) => row.message.id === range.startKey);
  const endIdx = list.findIndex((row) => row.message.id === range.endKey);
  const ids = new Set<string>();
  if (startIdx >= 0 && endIdx >= 0) {
    const from = Math.min(startIdx, endIdx);
    const to = Math.max(startIdx, endIdx);
    for (let i = from; i <= to; i += 1) {
      const id = list[i]?.message.id;
      if (id !== undefined) ids.add(id);
    }
    return ids;
  }
  if (startIdx >= 0) {
    for (let i = startIdx; i < list.length; i += 1) {
      const id = list[i]?.message.id;
      if (id !== undefined) ids.add(id);
    }
    return ids;
  }
  if (endIdx >= 0) {
    for (let i = 0; i <= endIdx; i += 1) {
      const id = list[i]?.message.id;
      if (id !== undefined) ids.add(id);
    }
    return ids;
  }
  if (
    props.highlightedId !== null &&
    list.some((row) => row.message.id === props.highlightedId)
  ) {
    ids.add(props.highlightedId);
  }
  return ids;
});

const virtualizer = useVirtualizer(
  computed(() => ({
    count: renderedRows.value.length,
    getScrollElement: () => props.windowItems === null ? scrollRef.value : windowScrollRef.value,
    estimateSize: () => 84,
    overscan: 8,
    getItemKey: (index: number) => renderedRows.value[index]?.message.id ?? index,
  })),
);
/**
 * 视口上方的行长高了，就把 `scrollTop` 往下推同样多（PSU-2.125）。
 *
 * 这是拿来覆盖 `virtual-core` 一个**刻意**的默认值：它对「已量过 + 正在往上
 * 滑」的重新测量跳过补偿（注释说是要躲开「往上滑时行乱跳的级联」）。可媒体到货
 * 恰好落在这一格：行先按占位态量过一次进了缓存，图片是几百毫秒后才到的第二次。
 * 实测：每帧只下发 8px，锁定行却走了 192px——那多出来的 184px 正是一张图从
 * `min-height: 96px` 撑到 280px。读者感受到的就是「滑了像没滑多少」。
 *
 * 阅读锚点取视口中部所在的消息：Mac 字体度量下，变高的图片可能刚好在视口
 * 顶端内侧。只按视口顶端比较会漏掉它，让后面的阅读位置跳动。
 * `useVirtualizer` 全程复用同一个实例（改 options 走 `setOptions`），而这一项是
 * **实例属性**不是 option，所以在这里赋一次就够了。
 */
virtualizer.value.shouldAdjustScrollPositionOnItemSizeChange = (item, _delta, instance) => {
  const offset = instance.scrollOffset;
  const height = instance.scrollRect?.height ?? 0;
  const readingUp = instance.isScrolling && instance.scrollDirection === "backward"
    && instance.itemSizeCache.has(item.key);
  const anchor = offset === null || height === 0 || !readingUp
    ? null
    : instance.getVirtualItemForOffset(offset + height / 2)?.start ?? null;
  return shouldCompensateForItemResize(item.start, offset, anchor);
};

const virtualRows = computed(() =>
  virtualizer.value.getVirtualItems().flatMap((item) => {
    const row = renderedRows.value[item.index];
    return row === undefined ? [] : [{ item, row }];
  }),
);
watch(() => renderedRows.value, rows => {
  pruneMessageMeasurements(virtualizer.value.itemSizeCache, new Set(rows.map(row => row.message.id)));
  // The virtualizer releases disconnected ResizeObserver nodes on a null ref.
  void nextTick(() => { virtualizer.value.measureElement(null); });
});
/**
 * 把虚拟窗口报上去（PSU-2.124）。
 *
 * 组件自己一直知道"现在画出来的是哪几条"——不必为头像再挂一套
 * `IntersectionObserver`。远程端此前取的是**已加载的全部**消息的发送者头像：
 * 往上翻三页就是 300 条，而屏幕上十几条。
 *
 * 监听的是 id 拼成的串而不是数组：虚拟器每滚一帧都重算一次数组，但窗口没动时
 * 内容是同一批，按数组身份监听等于每帧报一次。
 */
watch(
  () => virtualRows.value.map(({ row }) => row.message.id).join("\n"),
  () => {
    emit("visible-change", virtualRows.value.map(({ row }) => row.message.id));
  },
  { immediate: true },
);

const senderNamesShown = computed(
  () => props.showSenderNames ?? props.conversation?.is_group === true,
);
/**
 * 单聊里会话对面那个人的名字，转账详情用它说出「谁付的、谁收的」。
 *
 * **只有确知是单聊才给**：`is_group` 在远端可以是 null（「没被告知」），那时
 * 会话名可能是个群名，拿它当「对面那个人」就是编。群聊同理——群里对面不是一个
 * 固定的人，得看卡片上的标识。
 */
const counterpartName = computed(() =>
  props.conversation !== null && props.conversation.is_group === false
    ? props.conversation.display_name
    : null,
);
/**
 * 群转账的付款方/收款方在卡片上只有标识，名字从**已读到的消息**里接。两端通用、
 * 零额外请求；量过的覆盖率见 `senderNameLookup`。
 */
const memberName = computed(() =>
  senderNameLookup([...props.messagesById.values(), ...(props.windowItems ?? [])]),
);
const totalSize = computed(() => virtualizer.value.getTotalSize());
const currentRowsKey = (): string =>
  `${String(props.rows.length)}:${props.rows[0]?.message.id ?? ""}:${props.rows.at(-1)?.message.id ?? ""}`;
let lastTotalSizeRowsKey = currentRowsKey();
watch(
  totalSize,
  () => {
    const rowsKey = currentRowsKey();
    if (rowsKey !== lastTotalSizeRowsKey) {
      lastTotalSizeRowsKey = rowsKey;
      return;
    }
    if (
      !followingLatest
      || props.loading
      || props.windowItems !== null
      || prependAnchor !== null
      || nearbyLatestScrolling
      || props.rows.length === 0
    ) return;
    const scroll = scrollRef.value;
    if (scroll === null || scroll.clientHeight === 0) return;
    if (distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight) > 1) {
      scroll.scrollTop = scroll.scrollHeight;
      showScrollToBottom.value = false;
    }
  },
  { flush: "post" },
);

type ViewerItem = {
  attachment: RenderMessage["attachments"][number];
  senderName: string;
  createdAt: number;
};

const mediaItems = computed<ViewerItem[]>(() => {
  const messages = props.windowItems ?? props.rows.map((row) => row.message);
  return messages.flatMap((message) =>
    // A merged forward's own media belongs to the forward viewer's own gallery,
    // not this transcript-wide one -- interleaving it would let a swipe walk
    // out of the record it came from and into unrelated conversation images.
    message.app_card?.kind === "merged_forward"
      ? []
      : message.attachments
      .filter(
        (attachment) =>
          attachment.content_available &&
          (attachment.kind === "image" || attachment.kind === "video"),
      )
      .map((attachment) => ({
        attachment,
        senderName: message.sender_display_name ?? (message.is_self ? "我" : "未知成员"),
        createdAt: message.created_at,
      })),
  );
});
const mediaViewerOpen = ref(false);
const mediaViewerMounted = ref(false);
watch(
  mediaViewerOpen,
  (open) => {
    if (open) mediaViewerMounted.value = true;
  },
  { immediate: true },
);
const mediaViewerIndex = ref(0);
const moreOpen = ref(false);
const morePanel = ref<InstanceType<typeof Popover> | null>(null);
const moreTrigger = ref<HTMLButtonElement | null>(null);
const menuId = useId();
const menuItemAttrs = ({ context }: { context: { item: unknown } }): Record<string, string | undefined> => {
  const item = context.item;
  const id = typeof item === "object" && item !== null && "id" in item && typeof item.id === "string" ? item.id : null;
  return { "aria-describedby": id === null ? undefined : `${menuId}-${id}-description` };
};
const openMore = (event: Event): void => {
  if (moreTrigger.value === null) return;
  morePanel.value?.show(event, moreTrigger.value);
};
const closeMore = (): void => { morePanel.value?.hide(); moreTrigger.value?.focus(); };
const onMoreWrapEsc = (event: KeyboardEvent): void => {
  if (!moreOpen.value) return;
  event.stopPropagation();
  event.preventDefault();
  closeMore();
};
const toggleMore = (event: Event): void => { if (moreOpen.value) closeMore(); else openMore(event); };
watch(() => props.conversation?.id, () => { morePanel.value?.hide(); });
const showScrollToBottom = ref(false);
const showWindowScrollToBottom = ref(false);
const syncWindowScrollToBottom = (): void => {
  const scrollElement = windowScrollRef.value;
  showWindowScrollToBottom.value =
    scrollElement !== null &&
    shouldShowScrollToBottom(
      distanceFromBottom(
        scrollElement.scrollTop,
        scrollElement.clientHeight,
        scrollElement.scrollHeight,
      ),
    );
};

const showMedia = (attachmentId: string): boolean => {
  const index = mediaItems.value.findIndex(
    (item: ViewerItem) => item.attachment.id === attachmentId,
  );
  if (index < 0) return false;
  mediaViewerIndex.value = index;
  mediaViewerMounted.value = true;
  mediaViewerOpen.value = true;
  moreOpen.value = false;
  return true;
};

const openMedia = (attachmentId: string): void => {
  if (showMedia(attachmentId)) emit("open-media-layer", attachmentId);
};

const closeMedia = (): void => {
  mediaViewerOpen.value = false;
  emit("close-media-layer");
};

const openFirstMedia = (): void => {
  const first = mediaItems.value[0];
  if (first !== undefined) openMedia(first.attachment.id);
};

type FilePreviewTarget = {
  attachment: RenderMessage["attachments"][number];
  senderName: string;
  createdAt: number;
};

const filePreview = ref<FilePreviewTarget | null>(null);
const filePreviewMounted = ref(false);
watch(
  () => filePreview.value !== null,
  (open) => {
    if (open) filePreviewMounted.value = true;
  },
  { immediate: true },
);

const showFilePreview = (attachmentId: string): boolean => {
  const messages = props.windowItems ?? props.rows.map((row) => row.message);
  for (const message of messages) {
    const attachment = message.attachments.find((item) => item.id === attachmentId);
    if (attachment === undefined) continue;
    filePreviewMounted.value = true;
    filePreview.value = {
      attachment,
      senderName: message.is_self ? "我" : message.sender_display_name ?? "未知成员",
      createdAt: message.created_at,
    };
    return true;
  }
  return false;
};

// 和图片灯箱一样，这一层归路由管:开一层就压一条历史,手机上的系统「返回」
// 才关得掉它;换会话时新路由不带 file,这一层也就跟着上一个会话一起收走。
const openFilePreview = (attachmentId: string): void => {
  if (showFilePreview(attachmentId)) emit("open-file-layer", attachmentId);
};

const closeFilePreview = (): void => {
  filePreview.value = null;
  emit("close-file-layer");
};

const downloadFromPreview = async (attachmentId: string): Promise<void> => {
  const target = filePreview.value;
  if (target === null) return;
  downloadBlob(
    await props.loadAttachment(attachmentId),
    target.attachment.file_name ?? "attachment",
  );
};

const mediaScopeNotice = computed(() => {
  if (props.windowItems !== null) return "当前仅浏览定位窗口内已加载的媒体。";
  if (props.hasMore) return "当前仅浏览已加载消息中的媒体；向上加载后可扩大范围。";
  return null;
});

/**
 * 转录里的一个落点：**哪一条消息**、它当初离容器顶多远。
 *
 * 记消息而不是记下标：续读会把已加载那批的下标整体往后推 100，下标在贴入
 * 前后指的不是同一条。
 */
type TranscriptAnchor = {
  messageId: string;
  viewportOffset: number;
};

/** 续读前抢下的落点；贴完就用它把读者放回原处。 */
let prependAnchor: TranscriptAnchor | null = null;
let windowPrependAnchor: TranscriptAnchor | null = null;
let suppressTopLoad = props.windowItems !== null && props.highlightedId !== null;
let suppressedMainScrollSeen = false;
let suppressedWindowScrollSeen = false;
let scrollRestoreGeneration = 0;
let followGeneration = 0;
let followingLatest = true;
let nearbyLatestScrolling = false;
let latestRevealAnimation: Animation | null = null;
let pendingWindowTarget: string | null = null;
const cancelFollowing = (): void => {
  followingLatest = false;
  followGeneration += 1;
  latestRevealAnimation?.cancel();
  latestRevealAnimation = null;
  if (nearbyLatestScrolling) {
    nearbyLatestScrolling = false;
    const scroll = scrollRef.value;
    scroll?.scrollTo({ top: scroll.scrollTop, behavior: "instant" });
    if (scroll !== null) showScrollToBottom.value = shouldShowScrollToBottom(distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight));
  }
};
const onUserWheel = (): void => { cancelFollowing(); closeRowMenu(); };
const onScrollKey = (event: KeyboardEvent): void => {
  if (event.target instanceof Element && event.target.closest('input,textarea,[contenteditable="true"]')) return;
  if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) cancelFollowing();
};
const onScrollPointer = (event: PointerEvent): void => {
  // A scrollbar drag targets the scroll container; message clicks should remain ordinary clicks.
  if (event.target === scrollRef.value) cancelFollowing();
};

watch(() => props.rows, async (rows, previous) => {
  const scroll = scrollRef.value;
  if (scroll === null) return;
  // Historical prepend and contextual navigation keep their existing reading anchor.
  const shouldFollow = followingLatest && props.windowItems === null && prependAnchor === null
    && previous.length > 0 && rows.length > previous.length
    && rows[0]?.message.id === previous[0]?.message.id
    && rows.at(-1)?.message.id !== previous.at(-1)?.message.id
    && distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight) <= FOLLOW_LATEST_THRESHOLD_PX;
  const generation = followGeneration;
  await nextTick();
  if (scroll !== scrollRef.value) return;
  showScrollToBottom.value = shouldShowScrollToBottom(distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight));
  if (!shouldFollow) return;
  globalThis.requestAnimationFrame(() => {
    if (!followingLatest || generation !== followGeneration || scroll !== scrollRef.value || props.windowItems !== null) return;
    // No smooth-scroll animation or pending virtualizer target that could fight a user gesture.
    scroll.scrollTop = scroll.scrollHeight;
    showScrollToBottom.value = false;
  });
});

let fullTranscriptAnchor: TranscriptAnchor | null = null;

/**
 * 抢一个落点下来。
 *
 * `edge` 选的是拿视口哪一头那条当参照物：往上续读拿顶上那条（读者正要看它），
 * 退出定位窗口时拿底下那条（他刚才停在那儿）。
 */
const captureTranscriptAnchor = (edge: "first" | "last", inWindow = false): TranscriptAnchor | null => {
  const scrollElement = inWindow ? windowScrollRef.value : scrollRef.value;
  if (scrollElement === null) return null;
  const scrollBounds = scrollElement.getBoundingClientRect();
  const visibleRows = [...scrollElement.querySelectorAll<HTMLElement>(inWindow ? ".transcript-window-row" : ".transcript-row")].filter(
    (element) => {
      const bounds = element.getBoundingClientRect();
      return bounds.bottom > scrollBounds.top && bounds.top < scrollBounds.bottom;
    },
  );
  const visible = edge === "first" ? visibleRows[0] : visibleRows.at(-1);
  const messageId = visible?.dataset.messageId;
  if (visible === undefined || messageId === undefined) {
    // A scroll event can arrive before Vue paints the new virtual rows.
    if (typeof virtualizer.value.getVirtualItemForOffset !== "function") return null;
    const item = virtualizer.value.getVirtualItemForOffset(scrollElement.scrollTop + 1);
    const message = (inWindow ? windowRows.value : props.rows)[item?.index ?? -1]?.message;
    return item === undefined || message === undefined ? null : { messageId: message.id, viewportOffset: item.start - scrollElement.scrollTop };
  }
  return {
    messageId,
    viewportOffset: visible.getBoundingClientRect().top - scrollBounds.top,
  };
};

/**
 * 把读者放回落点上。
 *
 * 先拿消息在**现在这一批行里**的下标粗定位（它可能已经不在渲染窗口里了），
 * 再逐帧用它的真实位置校到当初那个偏移。贴入的那 100 条会陆续被量到，
 * 而它们全在锁定行**上方**——那部分由
 * `shouldAdjustScrollPositionOnItemSizeChange` 接住，这里只管落点。
 */
const restoreTranscriptAnchor = (anchor: TranscriptAnchor, generation: number, inWindow = false): void => {
  const scrollElement = inWindow ? windowScrollRef.value : scrollRef.value;
  if (scrollElement === null || generation !== scrollRestoreGeneration) return;
  const index = (inWindow ? windowRows.value : props.rows).findIndex((row) => row.message.id === anchor.messageId);
  if (index < 0) return;
  /*
   * 落点自己算，**不走 `scrollToIndex`**：那一条会在虚拟器里留下一个「待办滚动」，
   * 之后每次测量落地都再把视口拽回那个位置一次。读者紧接着自己滑（比如一路拐到
   * 最新一条）会被那个待办拽回来，那是另一种「滑了像没滑」。
   */
  const offset = virtualizer.value.getOffsetForIndex(index, "start")?.[0];
  if (offset !== undefined) {
    scrollElement.scrollTop = transcriptAnchorScrollTop(offset, anchor.viewportOffset);
  }
  suppressTopLoad = true;
  /*
   * 粗定位用的是虚拟器手上的测量值，而新贴的那一批还都是估算值。等它们被
   * 真的量到，再用锁定行的真实位置校一次。对齐了就停——帧数尽量少，那是一段
   * 读者自己滑不动的窗口。
   */
  let remainingFrames = 4;
  const settle = (): void => {
    const currentScroll = inWindow ? windowScrollRef.value : scrollRef.value;
    if (currentScroll === null || generation !== scrollRestoreGeneration) {
      suppressTopLoad = false;
      return;
    }
    const row = currentScroll.querySelector<HTMLElement>(
      `${inWindow ? '.transcript-window-row' : '.transcript-row'}[data-message-id="${CSS.escape(anchor.messageId)}"]`,
    );
    let settled = false;
    if (row !== null) {
      const rowStart =
        currentScroll.scrollTop +
        (row.getBoundingClientRect().top - currentScroll.getBoundingClientRect().top);
      const next = transcriptAnchorScrollTop(rowStart, anchor.viewportOffset);
      if (Math.abs(next - currentScroll.scrollTop) > 0.5) {
        currentScroll.scrollTop = next;
      } else {
        settled = true;
      }
    }
    remainingFrames -= 1;
    if (!settled && remainingFrames > 0 && typeof globalThis.requestAnimationFrame === "function") {
      globalThis.requestAnimationFrame(settle);
    } else {
      suppressTopLoad = false;
      if (inWindow && props.windowItems !== null) {
        requestOlderWindow();
        requestNewerWindow();
      }
    }
  };
  if (typeof globalThis.requestAnimationFrame === "function") {
    globalThis.requestAnimationFrame(settle);
  } else {
    settle();
  }
};

const requestOlderMessages = (): void => {
  if (props.latestLoading || props.fetchingNewer || props.pagingError !== null) return;
  const scrollElement = scrollRef.value;
  if (
    scrollElement === null ||
    !shouldLoadOlderMessages(
      scrollElement.scrollTop,
      OLDER_MESSAGES_THRESHOLD_PX,
      props.hasMore,
      props.fetchingMore,
    )
  ) {
    return;
  }
  prependAnchor = captureTranscriptAnchor("first");
  emit("load-more");
};

const requestOlderWindow = (): void => {
  if (suppressTopLoad || props.latestLoading || props.windowFetchingNewer) return;
  const scrollElement = windowScrollRef.value;
  if (
    scrollElement === null ||
    !shouldLoadOlderMessages(
      scrollElement.scrollTop,
      OLDER_MESSAGES_THRESHOLD_PX,
      props.windowHasMore,
      props.windowFetchingMore,
    )
  ) {
    return;
  }
  windowPrependAnchor = captureTranscriptAnchor("first", true);
  emit("load-more-window");
};

/**
 * 往新的那一头续读（PSU-2.55）。
 *
 * 不留位置快照：内容长在下面，`scrollTop` 一个像素都不动，视口里的东西原地
 * 不变。向上那一半必须补偿高度，这一半不必——两者不对称是**事实**如此，不是
 * 漏了一段。
 */
const requestNewerWindow = (): void => {
  if (suppressTopLoad || props.latestLoading || props.windowFetchingMore) return;
  const scrollElement = windowScrollRef.value;
  if (
    scrollElement === null ||
    !shouldLoadNewerMessages(
      distanceFromBottom(
        scrollElement.scrollTop,
        scrollElement.clientHeight,
        scrollElement.scrollHeight,
      ),
      OLDER_MESSAGES_THRESHOLD_PX,
      props.windowHasNewer,
      props.windowFetchingNewer,
    )
  ) {
    return;
  }
  windowPrependAnchor = captureTranscriptAnchor("first", true);
  emit("load-more-window-newer");
};

const requestNewerMessages = (): void => {
  const scroll = scrollRef.value;
  if (scroll === null || props.latestLoading || props.pagingError !== null || props.fetchingMore || !shouldLoadNewerMessages(
    distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight), OLDER_MESSAGES_THRESHOLD_PX, props.hasNewer, props.fetchingNewer,
  )) return;
  prependAnchor = captureTranscriptAnchor("first");
  emit("load-newer");
};

const onScroll = (): void => {
  followGeneration += 1;
  const current = scrollRef.value;
  followingLatest = current !== null && distanceFromBottom(current.scrollTop, current.clientHeight, current.scrollHeight) <= 1;
  if (followingLatest) nearbyLatestScrolling = false;
  if (suppressTopLoad) {
    suppressedMainScrollSeen = true;
  } else {
    requestOlderMessages();
    requestNewerMessages();
  }
  const scrollElement = scrollRef.value;
  showScrollToBottom.value = !nearbyLatestScrolling && scrollElement !== null && shouldShowScrollToBottom(
    distanceFromBottom(
      scrollElement.scrollTop,
      scrollElement.clientHeight,
      scrollElement.scrollHeight,
    ),
  );
};

const onWindowScroll = (): void => {
  syncWindowScrollToBottom();
  if (suppressTopLoad) {
    suppressedWindowScrollSeen = true;
    return;
  }
  requestOlderWindow();
  requestNewerWindow();
};

watch(
  () => props.rows,
  async () => {
    const anchor = prependAnchor;
    if (anchor === null) return;
    prependAnchor = null;
    await nextTick();
    restoreTranscriptAnchor(anchor, scrollRestoreGeneration);
  },
);

watch(
  () => props.windowItems,
  async (items, previousItems) => {
    const anchor = windowPrependAnchor;
    if (anchor === null) {
      if (items !== null) {
        await nextTick();
        syncWindowScrollToBottom();
      }
      return;
    }
    windowPrependAnchor = null;
    if (items !== null && previousItems != null && items[0]?.id === previousItems[0]?.id) {
      await nextTick();
      syncWindowScrollToBottom();
      return;
    }
    await nextTick();
    restoreTranscriptAnchor(anchor, scrollRestoreGeneration, true);
    syncWindowScrollToBottom();
  },
);

watch(
  () => props.windowFetchingNewer,
  async (fetching, wasFetching) => {
    if (wasFetching && !fetching && props.windowItems !== null) {
      await nextTick();
      requestOlderWindow();
    }
  },
);

watch(
  () => props.windowFetchingMore,
  async (fetching, wasFetching) => {
    if (wasFetching && !fetching && props.windowItems !== null) {
      await nextTick();
      requestNewerWindow();
    }
  },
);

watch(
  () => props.windowItems,
  async (items, previousItems) => {
    cancelFollowing();
    const generation = ++scrollRestoreGeneration;
    if (items === null) {
      pendingWindowTarget = null;
      showWindowScrollToBottom.value = false;
    }
    if (items !== null && previousItems === null) {
      // Mounting a context starts at scrollTop=0 until its target is positioned;
      // that is not an intention to load an older page.
      suppressTopLoad = true;
      const captured = captureTranscriptAnchor("last");
      if (captured !== null) fullTranscriptAnchor = captured;
    }
    mediaViewerOpen.value = false;
    prependAnchor = null;
    if (items !== null || previousItems === null || fullTranscriptAnchor === null) return;
    const anchorToRestore = fullTranscriptAnchor;
    fullTranscriptAnchor = null;
    await nextTick();
    restoreTranscriptAnchor(anchorToRestore, generation);
  },
);

watch(
  [() => props.activeMediaId, mediaItems],
  ([attachmentId]) => {
    if (attachmentId === null) {
      mediaViewerOpen.value = false;
      return;
    }
    if (!showMedia(attachmentId)) mediaViewerOpen.value = false;
  },
  { immediate: true },
);

watch(
  [() => props.activeFileId, () => props.windowItems ?? props.rows],
  ([attachmentId]) => {
    if (attachmentId === null) {
      filePreview.value = null;
      return;
    }
    if (!showFilePreview(attachmentId)) filePreview.value = null;
  },
  { immediate: true },
);

watch(
  () => props.conversation?.id,
  () => {
    cancelFollowing();
    followGeneration += 1;
    followingLatest = true;
    scrollRestoreGeneration += 1;
    prependAnchor = null;
    fullTranscriptAnchor = null;
    moreOpen.value = false;
    showScrollToBottom.value = false;
    showWindowScrollToBottom.value = false;
  },
);

const measureRow = (el: Element | ComponentPublicInstance | null): void => {
  if (el instanceof HTMLElement) {
    virtualizer.value.measureElement(el);
  }
};

const releaseMainScrollLoadGate = (): void => {
  const flush = (): void => {
    suppressTopLoad = false;
    if (suppressedMainScrollSeen) {
      suppressedMainScrollSeen = false;
      requestOlderMessages();
      requestNewerMessages();
    }
  };
  if (typeof globalThis.requestAnimationFrame === "function") {
    globalThis.requestAnimationFrame(flush);
  } else {
    flush();
  }
};

const scrollToIndex = (index: number, align: "center" | "end" = "center"): void => {
  suppressTopLoad = true;
  const pinEnd = align === "end" && props.windowItems === null && index === props.rows.length - 1;
  if (pinEnd) {
    followingLatest = true;
    lastTotalSizeRowsKey = currentRowsKey();
  }
  virtualizer.value.scrollToIndex(index, { align });
  if (pinEnd && scrollRef.value !== null && scrollRef.value.clientHeight > 0) {
    scrollRef.value.scrollTop = Math.max(0, scrollRef.value.scrollHeight - scrollRef.value.clientHeight);
    showScrollToBottom.value = false;
  } else if (!pinEnd && props.windowItems === null && scrollRef.value !== null) {
    showScrollToBottom.value = shouldShowScrollToBottom(
      distanceFromBottom(
        scrollRef.value.scrollTop,
        scrollRef.value.clientHeight,
        scrollRef.value.scrollHeight,
      ),
    );
  }
  suppressedMainScrollSeen = false;
  releaseMainScrollLoadGate();
};

const captureReadingPosition = (): void => {
  fullTranscriptAnchor = captureTranscriptAnchor("last");
};

const scrollToMessage = async (messageId: string): Promise<void> => {
  pendingWindowTarget = messageId;
  suppressTopLoad = true;
  await nextTick();
  // Local conversation metadata can arrive after the context response. Keep
  // the target until the actual reader mounts instead of losing the jump.
  if (readWindowScroll() === null) return;
  if (virtualizer.value.scrollElement !== readWindowScroll() || (virtualizer.value.scrollRect?.height ?? 0) <= 0) return;
  const generation = scrollRestoreGeneration;
  const index = windowRows.value.findIndex(row => row.message.id === messageId);
  if (index >= 0) virtualizer.value.scrollToIndex(index, { align: "center", behavior: "auto" });
  await new Promise<void>(resolve => globalThis.requestAnimationFrame(() => globalThis.requestAnimationFrame(() => resolve())));
  if (generation !== scrollRestoreGeneration) return;
  await nextTick();
  const scrollElement = windowScrollRef.value;
  if (scrollElement === null) { suppressTopLoad = false; return; }
  const row = [...scrollElement.querySelectorAll<HTMLElement>(".transcript-window-row")].find(
    (element) => element.dataset.messageId === messageId,
  );
  row?.scrollIntoView({ block: "center", inline: "nearest" });
  syncWindowScrollToBottom();
  suppressedWindowScrollSeen = false;
  if (row !== undefined && pendingWindowTarget === messageId) pendingWindowTarget = null;
  globalThis.requestAnimationFrame(() => {
    if (generation !== scrollRestoreGeneration) return;
    suppressTopLoad = false;
    syncWindowScrollToBottom();
    if (suppressedWindowScrollSeen) {
      suppressedWindowScrollSeen = false;
      requestOlderWindow();
      requestNewerWindow();
    }
  });
};
watch([windowScrollRef, () => props.highlightedId, () => virtualizer.value.scrollRect?.height ?? 0, () => virtualizer.value.scrollElement], ([element, highlighted]) => {
  const target = pendingWindowTarget ?? highlighted;
  if (element !== null && props.windowItems !== null && target !== null) void scrollToMessage(target);
});

const scrollToLatest = (mode: "nearby" | "loaded" = "loaded"): void => {
  cancelFollowing();
  scrollRestoreGeneration += 1;
  prependAnchor = null;
  fullTranscriptAnchor = null;
  followGeneration += 1;
  followingLatest = true;
  showScrollToBottom.value = false;
  suppressTopLoad = true;
  const scroll = scrollRef.value;
  const reducedMotion = globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (mode === "nearby") {
    nearbyLatestScrolling = !reducedMotion && scroll !== null;
    scroll?.scrollTo({ top: scroll.scrollHeight, behavior: reducedMotion ? "instant" : "smooth" });
  } else {
    lastTotalSizeRowsKey = currentRowsKey();
    if (props.rows.length > 0) virtualizer.value.scrollToIndex(props.rows.length - 1, {
      align: "end", behavior: "auto",
    });
    if (scroll !== null && scroll.clientHeight > 0) {
      scroll.scrollTop = Math.max(0, scroll.scrollHeight - scroll.clientHeight);
    }
    const channel = scroll?.querySelector<HTMLElement>(".transcript-virtual");
    if (channel !== undefined && channel !== null && typeof channel.animate === "function" && !reducedMotion) {
      // Only the newly loaded tail moves. Never animate across the old history.
      latestRevealAnimation = channel.animate([
        { transform: `translateY(${String(latestRevealDistance(scroll?.clientHeight ?? 0))}px)` },
        { transform: "translateY(0)" },
      ], { duration: 220, easing: "ease-out" });
    }
  }
  suppressedMainScrollSeen = false;
  releaseMainScrollLoadGate();
};

// ---------------------------------------------------------------------------
// 多选与导出（PSU-2.168）
// ---------------------------------------------------------------------------

const selection = useMessageSelectionStore();

/** 导出格式面板开着没有。 */
const sheetOpen = ref(false);
const exportError = ref<string | null>(null);
const transcriptRoot = ref<HTMLElement | null>(null);
/** 分享面板开着没有（PSU-2.182）。与导出面板互斥。 */
const shareSheetOpen = ref(false);
/**
 * 右键/长按那张菜单：开在哪一条上、开在视口哪一点（交互第二版）。
 *
 * 从前钉在行的左上角，正好压住头像右边的气泡开头——看起来不像右键菜单，
 * 倒像一个盖在消息上的按钮。现在照正常的右键菜单开在光标处，碰到视口边缘往里翻。
 */
const rowMenu = ref<{ id: string; x: number; y: number; touch: boolean } | null>(null);
const rowMenuRef = ref<HTMLElement | null>(null);
let rowMenuReturnFocus: HTMLElement | null = null;
let pressTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
let lastTouchAt = Number.NEGATIVE_INFINITY;

/**
 * 系统提示不可选：撤回、入群退群这类导出来只是噪音，PSU-2.26 也已经把它们
 * 移出了搜索索引。判据与那里同一个字段，不另立一套。
 */
const isSelectable = (message: RenderMessage): boolean => message.message_type !== "system";

/**
 * 眼下这一屏到底是哪几行。
 *
 * 定位窗口打开时读的是那一片，否则是完整转录。**两条路都要能多选**：只做完整
 * 转录的话，从搜索定位过来的读者会发现同一个长按菜单少了一项，而那个差别没有
 * 任何道理。
 */
const activeRows = computed(() => (props.windowItems === null ? props.rows : windowRows.value));
/** 当下**已加载**的那串 id，按转录顺序。区间选与导出顺序都以它为准。 */
const loadedOrder = computed(() => activeRows.value.map((row) => row.message.id));
const selectableIds = computed(
  () =>
    new Set(
      activeRows.value.filter((row) => isSelectable(row.message)).map((row) => row.message.id),
    ),
);
// A jump releases history pages, but explicitly selected messages remain usable
// until deselected or this selection scope closes. No other old rows are pinned.
const retainedLatestSelection = ref<RenderMessage[]>([]);
const selectedPositions = new Map<string, number>();
let readingOrderOffset = 0;
watch([() => selection.active, () => selection.picked], () => {
  retainedLatestSelection.value = retainedLatestSelection.value.filter(message => selection.active && selection.isPicked(message.id));
  for (const id of selectedPositions.keys()) if (!selection.active || !selection.isPicked(id)) selectedPositions.delete(id);
  if (!selection.active) readingOrderOffset = 0;
}, { flush: "sync" });
watch(activeRows, (rows, previous) => {
  if (!selection.active) return;
  const previousPositions = new Map(previous.map((row, index) => [row.message.id, index]));
  for (const [id, index] of previousPositions) if (selection.isPicked(id)) selectedPositions.set(id, readingOrderOffset + index);
  const overlap = rows.findIndex(row => previousPositions.has(row.message.id));
  // An overlapping row gives both bounded windows the same ordinal origin.
  // Cursor-free latest jumps have no overlap and follow the old window.
  readingOrderOffset += overlap < 0 ? previous.length : (previousPositions.get(rows[overlap]?.message.id ?? "") ?? 0) - overlap;
  const retained = new Map(retainedLatestSelection.value.map(message => [message.id, message]));
  for (const { message } of previous) if (selection.isPicked(message.id)) retained.set(message.id, message);
  retainedLatestSelection.value = [...retained.values()].filter(message => selection.isPicked(message.id));
}, { flush: "sync" });
const pickedMessages = computed(() => {
  // 定位窗口里的消息不一定在 `messagesById` 里（那是完整转录那一路的索引），
  // 所以先把眼下这一屏并进来再查。
  const lookup = new Map(retainedLatestSelection.value.map(message => [message.id, message]));
  for (const [id, message] of props.messagesById) lookup.set(id, message);
  for (const row of activeRows.value) lookup.set(row.message.id, row.message);
  const order = [...new Set([...retainedLatestSelection.value.map(message => message.id), ...loadedOrder.value])];
  const picked = selection.orderedIds(order).flatMap((id) => {
    const message = lookup.get(id);
    return message === undefined ? [] : [message];
  });
  const currentPositions = new Map(activeRows.value.map((row, index) => [row.message.id, readingOrderOffset + index]));
  const position = (id: string): number => currentPositions.get(id) ?? selectedPositions.get(id) ?? 0;
  return retainedLatestSelection.value.length === 0 ? picked
    : picked.sort((a, b) => a.created_at - b.created_at || position(a.id) - position(b.id));
});
const scrollToBottomVisible = computed((): boolean => {
  if (props.conversation === null || sheetOpen.value || shareSheetOpen.value || aiSheetOpen.value) {
    return false;
  }
  if (props.windowItems !== null) {
    return (
      props.windowItems.length > 0 &&
      (props.windowHasNewer ||
        showWindowScrollToBottom.value ||
        props.latestLoading ||
        props.latestError !== null)
    );
  }
  return (
    props.rows.length > 0 &&
    (showScrollToBottom.value ||
      props.hasNewer ||
      props.latestLoading ||
      props.latestError !== null)
  );
});

const requestLatest = (): void => {
  if (props.latestLoading) return;
  const scroll = scrollRef.value;
  if (
    props.windowItems === null &&
    !props.hasNewer &&
    props.latestError === null &&
    scroll !== null &&
    canScrollToLatestLocally(
      distanceFromBottom(scroll.scrollTop, scroll.clientHeight, scroll.scrollHeight),
      scroll.clientHeight,
    )
  ) {
    scrollToLatest("nearby");
    emit("reach-latest-locally");
    return;
  }
  fullTranscriptAnchor = null;
  retainedLatestSelection.value = pickedMessages.value;
  cancelFollowing();
  emit("jump-latest");
};
/**
 * 「保存媒体」在本单元**恒灰**（PSU-2.168），要到 2.171 才点亮。
 *
 * 它有明确的禁用态语义（这批里没有可保存的媒体），所以灰着不算假入口；
 * 但**按选中内容点亮它就是假入口**——那个动作这个单元还没有实现，点下去
 * 什么都不会发生。等真做了再把这里换成按附件判断。
 */
const saveMediaReady = false;

/**
 * 多选跟着「这一屏」走：换了会话、或在完整转录与定位窗口之间来回，就退出（评审 P1）。
 *
 * store 是全局的 Pinia，选中的是 id。不退的话，到了别的会话底栏还开着、还说
 * 「导出 N 条」，点下去却什么都导不出——那几个 id 根本不在眼下这一屏里。
 * 同一段定位窗口往上往下续读不算换屏（`windowItems` 只是变长），不退。
 */
const selectionScope = computed(
  () => `${props.conversation?.id ?? ""}|${props.windowItems === null ? "full" : "window"}`,
);
watch(selectionScope, () => {
  rowMenu.value = null;
  sheetOpen.value = false;
  shareSheetOpen.value = false;
  aiRequestSeq += 1;
  aiBusy.value = false;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  selection.exit();
});
onBeforeUnmount(() => {
  aiRequestSeq += 1;
  cancelRowPress();
  selection.exit();
});

const cancelRowPress = (): void => {
  if (pressTimer !== null) {
    globalThis.clearTimeout(pressTimer);
    pressTimer = null;
  }
};

const startRowPress = (event: TouchEvent, messageId: string): void => {
  lastTouchAt = Date.now();
  cancelRowPress();
  if (selection.active) return;
  const target = event.target;
  if (target instanceof Element && target.closest(".touch-row-actions") !== null) return;
  // Text and media controls keep the browser's native gesture. Only the avatar
  // starts whole-message actions; no timer races the native selection toolbar.
  if (!(target instanceof Element) || target.closest(".avatar-badge") === null) {
    closeRowMenu();
    return;
  }
  const touch = event.touches[0];
  const x = touch?.clientX ?? 0;
  const y = touch?.clientY ?? 0;
  pressTimer = globalThis.setTimeout(() => {
    if (!hasNativeSelection()) placeRowMenu(messageId, x, y, true);
  }, 420);
};

const openRowMenu = (event: MouseEvent, messageId: string): void => {
  cancelRowPress();
  if (selection.active) return;
  const touch =
    ("pointerType" in event && event.pointerType === "touch") ||
    Date.now() - lastTouchAt < 1500;
  if (touch) {
    const target = event.target;
    if (!(target instanceof Element) || target.closest(".avatar-badge") === null) {
      closeRowMenu();
      return;
    }
    if (hasNativeSelection()) return;
    event.preventDefault();
    placeRowMenu(messageId, event.clientX, event.clientY, true);
    return;
  }
  event.preventDefault();
  placeRowMenu(messageId, event.clientX, event.clientY);
};

/** 开在这一点；量出菜单自己的尺寸之后，超出视口的那一边往里翻。 */
const placeRowMenu = (messageId: string, x: number, y: number, touch = false): void => {
  rowMenuReturnFocus =
    globalThis.document.activeElement instanceof HTMLElement
      ? globalThis.document.activeElement
      : null;
  rowMenu.value = { id: messageId, x, y, touch };
  if (touch) return;
  void nextTick(() => {
    const menu = rowMenuRef.value;
    const current = rowMenu.value;
    if (menu === null || current === null) return;
    const { innerWidth, innerHeight } = globalThis;
    const width = menu.offsetWidth;
    const height = menu.offsetHeight;
    const flippedX = x + width > innerWidth - 4 ? Math.max(4, x - width) : x;
    const flippedY = y + height > innerHeight - 4 ? Math.max(4, y - height) : y;
    if (flippedX !== x || flippedY !== y) rowMenu.value = { ...current, x: flippedX, y: flippedY };
    menu.querySelector<HTMLButtonElement>('button[role="menuitem"]:not(:disabled)')?.focus({ preventScroll: true });
  });
};

const closeRowMenu = (restoreFocus = false): void => {
  rowMenu.value = null;
  if (restoreFocus && rowMenuReturnFocus?.isConnected) {
    rowMenuReturnFocus.focus({ preventScroll: true });
  }
  rowMenuReturnFocus = null;
};
const dismissRowMenu = (): void => { closeRowMenu(false); };

const onRowMenuKeydown = (event: KeyboardEvent): void => {
  const menu = rowMenuRef.value;
  if (menu === null) return;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    closeRowMenu(true);
    return;
  }
  if (event.key === "Tab") {
    closeRowMenu(false);
    return;
  }
  const items = [...menu.querySelectorAll<HTMLButtonElement>('button[role="menuitem"]:not(:disabled)')];
  if (items.length === 0) return;
  const currentIndex = items.findIndex((item) => item === globalThis.document.activeElement);
  if (event.key === "ArrowDown") {
    event.preventDefault();
    items[(currentIndex + 1 + items.length) % items.length]?.focus();
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    items[(currentIndex - 1 + items.length) % items.length]?.focus();
  } else if (event.key === "Home") {
    event.preventDefault();
    items[0]?.focus();
  } else if (event.key === "End") {
    event.preventDefault();
    items[items.length - 1]?.focus();
  }
};

const rowMenuStyle = computed(() =>
  rowMenu.value === null
    ? {}
    : { left: `${String(rowMenu.value.x)}px`, top: `${String(rowMenu.value.y)}px` },
);

/**
 * 点菜单外面、滚滚轮、按 Esc、窗口失焦，都收起来——和系统右键菜单一样。
 *
 * **不挂在 `scroll` 上**：图片到货、虚拟列表补偿位置都会让转录自己滚一下，
 * 菜单会刚开就被关掉（e2e 抓到的，时红时绿）。只有人滚的才算。
 */
const onGlobalPointerDown = (event: Event): void => {
  const target = event.target;
  if (rowMenu.value === null) return;
  if (target instanceof Node && rowMenuRef.value?.contains(target) === true) return;
  if (target instanceof Element && target.closest(".touch-row-actions") !== null) return;
  closeRowMenu();
};

const enterSelection = (messageId: string): void => {
  closeRowMenu();
  selection.enter(messageId, selectableIds.value);
};

const beginSelection = (): void => {
  cancelRowPress();
  closeRowMenu();
  moreOpen.value = false;
  globalThis.getSelection()?.removeAllRanges();
  selection.begin();
  void nextTick(() => {
    if (globalThis.document.activeElement === moreTrigger.value) {
      (activeScrollEl.value ?? transcriptRoot.value)?.focus({ preventScroll: true });
    }
  });
};

const hasNativeSelection = (): boolean => {
  const picked = globalThis.getSelection();
  return picked !== null && !picked.isCollapsed && selectionRowId(picked) !== null;
};

const onNativeSelectionChange = (): void => {
  if (!hasNativeSelection()) return;
  cancelRowPress();
  closeRowMenu();
};

/** 选区的起点落在哪一条消息里；不在任何一条里就是 null。 */
const selectionRowId = (picked: Selection | null): string | null => {
  const node = picked?.anchorNode ?? null;
  if (node === null) return null;
  const element = node instanceof Element ? node : node.parentElement;
  return element?.closest<HTMLElement>("[data-message-id]")?.dataset.messageId ?? null;
};

/**
 * 菜单里的「复制」：有选中的文字、而且就在这一条里，就只复制选中的那段；
 * 否则复制这一条（和多选的「复制」同一种格式：时间 发送人：正文）。
 */
const copyOne = async (messageId: string): Promise<void> => {
  closeRowMenu();
  const picked = globalThis.getSelection();
  const selectedText = picked?.toString() ?? "";
  const message = activeRows.value.find((row) => row.message.id === messageId)?.message;
  if (message === undefined) return;
  const text =
    selectedText.trim() !== "" && selectionRowId(picked) === messageId
      ? selectedText
      : selectionCopyText([message]);
  // 成功不吵，和多选的「复制」一样；复制不了才说。
  const copied = await copyText(text);
  exportNotice.value = copied ? null : warnNotice("这个环境不让复制到剪贴板。");
};

/**
 * 多选态下整行可点——不用瞄准那个小圆圈。
 *
 * 必须走**捕获**阶段并就地拦下：气泡里的图片、文件、引用各自都有点击处理，
 * 冒泡阶段接的话，勾选一条图片消息会顺手把灯箱打开。
 */
const onRowClickCapture = (event: MouseEvent, messageId: string): void => {
  if (!selection.active) return;
  event.stopPropagation();
  event.preventDefault();
  if (exportBusy.value || shareBusy.value || aiBusy.value) return;
  if (!selectableIds.value.has(messageId)) return;
  // Shift+点击：从上一次点的那条连选到这一条（交互第二版）。
  if (event.shiftKey) selection.extendTo(messageId, loadedOrder.value, selectableIds.value);
  else selection.toggle(messageId);
};

// --- 框选（交互第二版，照 PC 微信：按住左键拉出一个灰色框）------------------

/** 两条路（完整转录 / 定位窗口）各有自己的滚动区，框选跟着眼下那一个走。 */
const activeScrollEl = computed(() =>
  props.windowItems === null ? scrollRef.value : windowScrollRef.value,
);

/**
 * 每一条消息在滚动内容里的上下沿。
 *
 * 完整转录是虚拟列表，画出来的只有十几行，拉框自动滚的时候框早就越过了它们——
 * 所以按**虚拟器的量表**算（没量过的用估计高度），不去 DOM 里找。
 * 定位窗口是一次画全的，直接量 DOM。
 */
const rowExtents = (): RowExtent[] => {
  const scroller = activeScrollEl.value;
  if (scroller === null) return [];
  const scrollerTop = scroller.getBoundingClientRect().top - scroller.scrollTop;
  if (props.windowItems !== null) {
    return [...scroller.querySelectorAll<HTMLElement>("[data-message-id]")].map((row) => {
      const box = row.getBoundingClientRect();
      return {
        id: row.dataset.messageId ?? "",
        top: box.top - scrollerTop,
        bottom: box.bottom - scrollerTop,
      };
    });
  }
  const channel = scroller.querySelector<HTMLElement>(".transcript-virtual");
  const offset = channel === null ? 0 : channel.getBoundingClientRect().top - scrollerTop;
  return virtualizer.value.measurementsCache.flatMap((item) => {
    const id = props.rows[item.index]?.message.id;
    return id === undefined ? [] : [{ id, top: offset + item.start, bottom: offset + item.end }];
  });
};

/** 多选态下开始拉框那一刻已经选了哪些：框是往它上面加，缩回来时要还原成它。 */
let pickedBeforeMarquee = new Set<string>();
const marquee = useMarqueeSelect({
  container: activeScrollEl,
  rowExtents,
  selecting: () => selection.active,
  onStart: () => {
    closeRowMenu();
    pickedBeforeMarquee = new Set(selection.active ? selection.picked : []);
  },
  onLive: (ids) => {
    selection.pickMany(ids, selectableIds.value, pickedBeforeMarquee);
  },
  onFinish: (ids) => {
    selection.pickMany(ids, selectableIds.value, pickedBeforeMarquee);
  },
});

/**
 * 多选态的键盘：`Esc` 退出，`Ctrl+A` 全选眼下已加载的。
 * 焦点在输入框里时一律不管，那里的 `Ctrl+A` 是全选文字。
 */
const onKeydown = (event: KeyboardEvent): void => {
  if (event.key === "Escape" && rowMenu.value !== null) {
    closeRowMenu(true);
    return;
  }
  if (
    !selection.active ||
    sheetOpen.value ||
    shareSheetOpen.value ||
    aiSheetOpen.value ||
    exportBusy.value ||
    shareBusy.value ||
    aiBusy.value
  ) {
    return;
  }
  const target = event.target;
  if (
    target instanceof HTMLElement &&
    target.closest("input, textarea, [contenteditable]") !== null
  ) {
    return;
  }
  if (event.key === "Escape") {
    selection.exit();
  } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") {
    event.preventDefault();
    selection.selectAll(loadedOrder.value, selectableIds.value);
  }
};

onMounted(() => {
  globalThis.document.addEventListener("selectionchange", onNativeSelectionChange);
  globalThis.addEventListener("keydown", onKeydown);
  globalThis.addEventListener("mousedown", onGlobalPointerDown, true);
  globalThis.addEventListener("blur", dismissRowMenu);
  globalThis.addEventListener("resize", dismissRowMenu);
});
onBeforeUnmount(() => {
  cancelFollowing();
  globalThis.document.removeEventListener("selectionchange", onNativeSelectionChange);
  globalThis.removeEventListener("keydown", onKeydown);
  globalThis.removeEventListener("mousedown", onGlobalPointerDown, true);
  globalThis.removeEventListener("blur", dismissRowMenu);
  globalThis.removeEventListener("resize", dismissRowMenu);
});

const copySelection = async (): Promise<void> => {
  const copied = await copyText(selectionCopyText(pickedMessages.value));
  exportNotice.value = copied ? null : warnNotice("这个环境不让复制到剪贴板。");
};

// --- 导出 -------------------------------------------------------------------

const exportFormat = ref<ExportFormat>("bundle");
const useOriginals = ref(false);
/** 「视频」那一行的开关：关掉就只留封面（原型第 5 块）。 */
const includeVideos = ref(true);
/** 导出过程中的那句进度，面板的按钮上显示。 */
const exportProgress = ref<string | null>(null);
/** 压缩包的清单：面板靠它把个数与大小说在前面，导出也照它取字节。 */
const bundlePlan = computed<BundlePlan | null>(() =>
  exportFormat.value === "bundle" || exportFormat.value === "markdown"
    ? planBundle(pickedMessages.value, {
        includeVideos: includeVideos.value,
        useOriginals: useOriginals.value,
        voiceExtension: props.loadVoiceMp3 === undefined ? "wav" : "mp3",
      })
    : null,
);
/** 这批里能带上的图片张数，面板上如实说，也决定「用原图」开关亮不亮。 */
const pickedImageCount = computed(() =>
  pickedMessages.value.reduce(
    (total, message) =>
      total +
      message.attachments.filter(
        (attachment) =>
          attachment.content_available &&
          (attachment.kind === "image" || attachment.kind === "emoji"),
      ).length,
    0,
  ),
);

const exportMessages = ref<RenderMessage[] | null>(null);
const exportCache = ref<Map<string, Blob>>(new Map());
const exportDocRef = ref<{ $el?: unknown } | null>(null);
const exportBusy = ref(false);
/**
 * 转录下沿浮着的那句话。`warn` = 有东西没做成（缺图、失败），要用户留意；
 * `info` = 纯告知（「已切成 3 张」），用平静的底色。
 */
interface TranscriptNotice {
  text: string;
  tone: "info" | "warn";
}
const warnNotice = (text: string): TranscriptNotice => ({ text, tone: "warn" });
const infoNotice = (text: string): TranscriptNotice => ({ text, tone: "info" });
const exportNotice = ref<TranscriptNotice | null>(null);
/**
 * 导出结果那句话浮在转录区下沿，8 秒自己走、悬停暂停、✕ 立刻关（交互第二版，
 * 用户在原型上点定「一律 8 秒」）。从前是一条满宽的框贴在底边、关不掉。
 */
const noticeDismissal = useAutoDismiss(exportNotice, 8_000);

/**
 * 屏外那份文档取字节的通道：**只从已经解好的 Map 里拿**。
 *
 * 解不到的那几张不在 Map 里，这里就 reject——组件照它自己的规矩画占位，
 * 和 App 里「这张图还没缓存」是同一个样子，不会凭空多出一种状态。
 */
const exportLoader = (attachmentId: string): Promise<Blob> => {
  const blob = exportCache.value.get(attachmentId);
  return blob === undefined
    ? Promise.reject(new Error("attachment not preloaded"))
    : Promise.resolve(blob);
};

// ——— 在线分享（PSU-2.182）———
// API 可选注入：转录组件在很多用例里单独挂载，没有 API 就没有「分享」这件事。
const shareApi = inject(archiveApiKey, null);
const router = inject(routerKey, null);
const capabilities = useCapabilityStore();
const agentAccessState = computed(() =>
  capabilityState(capabilities.deployment, capabilities.states, "agent-access"),
);
const agentAccessAvailable = computed(() => agentAccessState.value === "available");
const selectionHasMedia = computed(() =>
  pickedMessages.value.some((message) => message.attachments.length > 0),
);
const aiSheetOpen = ref(false);
const aiSheetMode = ref<"unauthorized" | "disabled" | "first-copied">("disabled");
const aiGuideDontShowAgain = ref(false);
const aiBusy = ref(false);
const aiError = ref<string | null>(null);
const aiStatus = ref<AgentAccessStatus | null>(null);
const aiNeedsReauth = ref(false);
const aiReauthFields = ref<ServerManagementHandle | null>(null);
let pendingAiOperationId: string | null = null;
let aiRequestSeq = 0;
const aiGrantPlan = computed(() => {
  const accountId = props.accountId;
  const conv = props.conversation;
  if (accountId === null || accountId === "" || conv === null) return null;
  return planGrantForConversation(aiStatus.value?.grants ?? [], accountId, conv.id);
});
const aiChatTargetLabel = computed(() =>
  props.conversation?.is_group === true ? "本群" : "该会话",
);
const aiBlockedMessage = computed<string | null>(() => {
  if (aiGrantPlan.value?.kind !== "blocked") return null;
  return aiGrantPlan.value.reason === "limit_reached"
    ? "已达 500 个聊天授权上限，请先去设置调整。"
    : "已有授权存在冲突或待同步，请先去设置处理。";
});
const shareState = computed(() =>
  capabilityState(capabilities.deployment, capabilities.states, "share"),
);
/** 「分享」出不出现：能力清单说这一端没有就不出现；未配置照样出现。 */
const canShare = computed(() => shareApi !== null && shareState.value !== "unsupported");
/**
 * 没配对时的配置入口。只有认领了增量同步的一端（本机）才谈得上「接入远程归档」；
 * 远程网页上没有这一页。
 */
const sharePairingPath = computed(() =>
  capabilityState(capabilities.deployment, capabilities.states, "incremental-sync") ===
  "unsupported"
    ? null
    : "/pairing",
);
const shareSnapshot = ref<RenderMessage[] | null>(null);
const shareSourceNote = ref<string | null>(null);
onBeforeUnmount(() => {
  shareSnapshot.value = null;
  shareSourceNote.value = null;
});
const shareMessages = computed(() => shareSnapshot.value ?? pickedMessages.value);
const shareExpiry = ref<ShareExpiry>(7);
const shareHideNames = ref(false);
const shareUseOriginals = ref(false);
const shareBusy = ref(false);
const shareProgress = ref<string | null>(null);
const shareError = ref<string | null>(null);
const shareResult = ref<{ link: string; expiresAt: number | null } | null>(null);
// 分享里的语音一律是存着的那份 wav：两端一致，远端有就能复制（PSU-2.185）。
const SHARE_VOICE_EXTENSION = "wav";
const sharePlan = computed(() =>
  shareSheetOpen.value
    ? planShare(shareMessages.value, {
        useOriginals: shareUseOriginals.value,
        voiceExtension: SHARE_VOICE_EXTENSION,
      })
    : null,
);

const openShareSheet = (): void => {
  if (exportBusy.value || shareBusy.value || aiBusy.value) return;
  sheetOpen.value = false;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  shareError.value = null;
  shareResult.value = null;
  shareSnapshot.value = freezeShareMessages(pickedMessages.value);
  shareSourceNote.value = props.sourceFreshness;
  shareSheetOpen.value = true;
};

const closeShareSheet = (): void => {
  if (shareBusy.value) return;
  shareSheetOpen.value = false;
  // 链接已经生成：这一批的事办完了，和导出完成一样退出多选。
  if (shareResult.value !== null) selection.exit();
  shareSnapshot.value = null;
  shareResult.value = null;
};

const closeAiSheet = (): void => {
  if (aiBusy.value) return;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  aiReauthFields.value?.clear();
};

const openExportSheet = (): void => {
  if (exportBusy.value || shareBusy.value || aiBusy.value) return;
  shareSheetOpen.value = false;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  sheetOpen.value = true;
};
const closeTaskSheet = (): void => {
  if (exportBusy.value || shareBusy.value || aiBusy.value) return;
  if (shareSheetOpen.value) closeShareSheet();
  else if (aiSheetOpen.value) closeAiSheet();
  else sheetOpen.value = false;
};

const isAiRequestCurrent = (
  seq: number,
  accountId: string,
  convId: string,
): boolean =>
  seq === aiRequestSeq &&
  props.accountId === accountId &&
  props.conversation?.id === convId &&
  selection.active;

type AiHandoffCopyOutcome = "guide" | "copied" | "disabled" | "failed";

const createAndCopyAiHandoff = async (
  accountId: string,
  conv: RenderConversation,
  selectedSnapshot: readonly RenderMessage[],
  seq: number,
): Promise<AiHandoffCopyOutcome> => {
  if (!isAiRequestCurrent(seq, accountId, conv.id)) return "failed";
  if (shareApi?.createAgentSelectionHandoff === undefined) {
    openAiSheet("disabled");
    return "disabled";
  }
  const handoff = await shareApi.createAgentSelectionHandoff({
    account_id: accountId,
    conversation_id: conv.id,
    message_ids: selectedSnapshot.map((message) => message.id),
  });
  if (!isAiRequestCurrent(seq, accountId, conv.id)) return "failed";
  const prompt = formatAgentSelectionPrompt({
    handoff,
    displayName: conv.display_name,
    messages: selectedSnapshot,
  });
  const copied = await copyText(prompt);
  if (!isAiRequestCurrent(seq, accountId, conv.id)) return "failed";
  if (!copied) {
    exportNotice.value = warnNotice("这个环境不让复制到剪贴板。");
    return "failed";
  }
  if (!hasSeenAiMcpGuide()) {
    exportNotice.value = null;
    openAiSheet("first-copied");
    return "guide";
  }
  exportNotice.value = infoNotice("已复制引用，可直接粘贴给 AI");
  return "copied";
};

const openAiSheet = (mode: "unauthorized" | "disabled" | "first-copied"): void => {
  sheetOpen.value = false;
  shareSheetOpen.value = false;
  aiSheetMode.value = mode;
  if (mode === "first-copied") aiGuideDontShowAgain.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  aiSheetOpen.value = true;
};

const acknowledgeAiMcpGuide = (): void => {
  if (aiBusy.value) return;
  if (aiGuideDontShowAgain.value) {
    markAiMcpGuideSeen();
  }
  closeAiSheet();
  exportNotice.value = infoNotice("已复制引用，可直接粘贴给 AI");
};

const isAgentAccessUnavailableError = (error: unknown): boolean =>
  error instanceof ArchiveApiError &&
  (error.code === "NOT_FOUND" ||
    error.code === "AGENT_ACCESS_NOT_CONFIGURED" ||
    error.code === "FEATURE_UNSUPPORTED");

const runCopyForAi = async (): Promise<void> => {
  const selectedSnapshot = [...pickedMessages.value];
  if (aiBusy.value || exportBusy.value || shareBusy.value || selectedSnapshot.length === 0) {
    return;
  }
  if (selectedSnapshot.length > MAX_AI_SELECTION_MESSAGES) {
    exportNotice.value = warnNotice("一次最多引用 500 条消息");
    return;
  }
  const conv = props.conversation;
  if (conv === null) return;
  if (!agentAccessAvailable.value || shareApi === null) {
    aiError.value = null;
    openAiSheet("disabled");
    return;
  }
  const accountId = props.accountId;
  if (accountId === null || accountId === "") {
    exportNotice.value = warnNotice("尚未选择账号，暂时无法使用 AI 引用。");
    return;
  }
  const seq = ++aiRequestSeq;
  aiBusy.value = true;
  exportNotice.value = null;
  aiError.value = null;
  try {
    const status = await shareApi.getAgentAccess();
    if (!isAiRequestCurrent(seq, accountId, conv.id)) return;
    aiStatus.value = status;
    if (!status.enabled) {
      openAiSheet("disabled");
      return;
    }
    if (isConversationAuthorized(status.grants, accountId, conv.id)) {
      await createAndCopyAiHandoff(accountId, conv, selectedSnapshot, seq);
      return;
    }
    openAiSheet("unauthorized");
  } catch (error: unknown) {
    if (!isAiRequestCurrent(seq, accountId, conv.id)) return;
    if (isAgentAccessUnavailableError(error)) {
      openAiSheet("disabled");
      return;
    }
    exportNotice.value = warnNotice(
      error instanceof ArchiveApiError ? error.message : "暂时无法读取 MCP 状态，请稍后再试。",
    );
  } finally {
    if (seq === aiRequestSeq) aiBusy.value = false;
  }
};

const submitGrantForConversation = async (
  plan: Exclude<ReturnType<typeof planGrantForConversation>, { kind: "blocked" }>,
  accountId: string,
  conversationId: string,
  operationId: string,
): Promise<void> => {
  if (shareApi === null) return;
  if (plan.kind === "create") {
    await shareApi.createAgentGrant(
      accountId,
      { mode: "selected", conversation_ids: [conversationId] },
      operationId,
    );
    return;
  }
  await shareApi.updateAgentGrant(
    plan.grant.id,
    plan.grant.version,
    operationId,
    plan.scope,
  );
};

const retryAfterGrantConflict = async (
  accountId: string,
  conv: RenderConversation,
  selectedSnapshot: readonly RenderMessage[],
  seq: number,
): Promise<"closed" | "keep-open" | "none"> => {
  if (shareApi === null) return "none";
  try {
    const refreshed = await shareApi.getAgentAccess();
    if (!isAiRequestCurrent(seq, accountId, conv.id)) return "none";
    aiStatus.value = refreshed;
    if (!isConversationAuthorized(refreshed.grants, accountId, conv.id)) return "none";
    const outcome = await createAndCopyAiHandoff(accountId, conv, selectedSnapshot, seq);
    return outcome === "guide" || outcome === "disabled" ? "keep-open" : "closed";
  } catch {
    return "none";
  }
};

const handleAuthorizeError = async (
  error: unknown,
  accountId: string,
  conv: RenderConversation,
  selectedSnapshot: readonly RenderMessage[],
  seq: number,
): Promise<"closed" | "keep-open" | "none"> => {
  if (!isAiRequestCurrent(seq, accountId, conv.id)) return "none";
  if (error instanceof ArchiveApiError && error.code === "REMOTE_REAUTH_FRESH_REQUIRED") {
    aiNeedsReauth.value = true;
    return "none";
  }
  if (error instanceof ArchiveApiError && error.code === "POLICY_CONFLICT") {
    const recovered = await retryAfterGrantConflict(accountId, conv, selectedSnapshot, seq);
    if (recovered !== "none") return recovered;
  }
  if (!isAiRequestCurrent(seq, accountId, conv.id)) return "none";
  aiError.value =
    error instanceof ArchiveApiError ? error.message : `授权${aiChatTargetLabel.value}失败，请稍后重试。`;
  return "none";
};

const finishAiSheetSuccess = (): void => {
  pendingAiOperationId = null;
  aiNeedsReauth.value = false;
  aiSheetOpen.value = false;
};

const ensureAiReauthReady = async (
  seq: number,
  accountId: string,
  convId: string,
): Promise<boolean> => {
  if (!aiNeedsReauth.value) return true;
  const verified = await aiReauthFields.value?.authorize();
  if (!isAiRequestCurrent(seq, accountId, convId) || !aiSheetOpen.value) return false;
  if (!verified) return false;
  aiNeedsReauth.value = false;
  aiReauthFields.value?.clear();
  return true;
};

const executeAuthorizeGrantAndCopy = async (
  plan: Exclude<ReturnType<typeof planGrantForConversation>, { kind: "blocked" }>,
  accountId: string,
  conv: RenderConversation,
  selectedSnapshot: readonly RenderMessage[],
  seq: number,
): Promise<void> => {
  if (!(await ensureAiReauthReady(seq, accountId, conv.id))) return;
  const operationId = pendingAiOperationId ?? globalThis.crypto.randomUUID();
  pendingAiOperationId = operationId;
  await submitGrantForConversation(plan, accountId, conv.id, operationId);
  if (!isAiRequestCurrent(seq, accountId, conv.id) || !aiSheetOpen.value) return;
  const outcome = await createAndCopyAiHandoff(accountId, conv, selectedSnapshot, seq);
  if (
    isAiRequestCurrent(seq, accountId, conv.id) &&
    outcome !== "guide" &&
    outcome !== "disabled"
  ) {
    finishAiSheetSuccess();
  }
};

const authorizeConversationAndCopyAi = async (): Promise<void> => {
  const accountId = props.accountId;
  const conv = props.conversation;
  const selectedSnapshot = [...pickedMessages.value];
  if (shareApi === null || !accountId || conv === null || selectedSnapshot.length === 0) return;
  if (aiBusy.value || exportBusy.value || shareBusy.value) return;
  const plan = planGrantForConversation(aiStatus.value?.grants ?? [], accountId, conv.id);
  if (plan.kind === "blocked") return;
  const seq = ++aiRequestSeq;
  aiBusy.value = true;
  aiError.value = null;
  try {
    await executeAuthorizeGrantAndCopy(plan, accountId, conv, selectedSnapshot, seq);
  } catch (error: unknown) {
    const recovered = await handleAuthorizeError(error, accountId, conv, selectedSnapshot, seq);
    if (recovered === "closed" && isAiRequestCurrent(seq, accountId, conv.id)) {
      finishAiSheetSuccess();
    }
  } finally {
    if (seq === aiRequestSeq) aiBusy.value = false;
  }
};

const switchAiToMarkdownExport = (): void => {
  if (aiBusy.value || exportBusy.value || shareBusy.value) return;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  shareSheetOpen.value = false;
  exportFormat.value = "markdown";
  exportError.value = null;
  sheetOpen.value = true;
};

const copyPlainTextFromAiGuide = async (): Promise<void> => {
  if (aiBusy.value) return;
  await copySelection();
  if (exportNotice.value === null) {
    exportNotice.value = infoNotice("已复制纯文本");
  }
  aiSheetOpen.value = false;
};

const goToAgentAccessSettings = async (): Promise<void> => {
  if (aiBusy.value) return;
  aiSheetOpen.value = false;
  aiNeedsReauth.value = false;
  aiError.value = null;
  pendingAiOperationId = null;
  await nextTick();
  if (router === null) return;
  await router.push({
    name: capabilities.deployment === "remote" ? "remote-settings" : "settings",
    hash: "#agent-access",
  });
};

const runShareNow = async (): Promise<void> => {
  const messages = shareMessages.value;
  if (shareApi === null || messages.length === 0 || shareBusy.value || exportBusy.value) return;
  shareBusy.value = true;
  shareError.value = null;
  try {
    const { share, missing } = await runShare(
      shareApi,
      messages,
      {
        loadAttachment: props.shareLoaders?.loadAttachment ?? props.loadAttachment,
        loadThumbnail:
          props.shareLoaders === undefined ? props.loadThumbnail : props.shareLoaders.loadThumbnail,
        loadVoiceMp3: undefined,
      },
      {
        expiresInDays: shareExpiry.value,
        hideNames: shareHideNames.value,
        useOriginals: shareUseOriginals.value,
        conversationName: props.conversation?.display_name ?? "",
        voiceExtension: SHARE_VOICE_EXTENSION,
        onProgress: (text) => {
          shareProgress.value = text;
        },
      },
    );
    shareResult.value = { link: shareLink(share, currentOrigin()), expiresAt: share.expires_at };
    const words = describeMissing(missing);
    if (words !== null) exportNotice.value = warnNotice(`链接已生成，但${words}`);
  } catch (error: unknown) {
    shareError.value =
      error instanceof ArchiveApiError ? error.message : "没能生成链接，请稍后再试。";
  } finally {
    shareBusy.value = false;
    shareProgress.value = null;
  }
};

const runExport = async (): Promise<void> => {
  const messages = pickedMessages.value;
  if (messages.length === 0 || exportBusy.value || shareBusy.value || aiBusy.value) return;
  const format = exportFormat.value;
  const keepOriginals = useOriginals.value;
  exportBusy.value = true;
  exportError.value = null;
  exportNotice.value = null;
  try {
    if (format === "markdown") {
      const { exportMarkdownArchive } = await import("@/lib/exportDocument/markdown");
      const result = await exportMarkdownArchive({
        conversationName: props.conversation?.display_name ?? "",
        messages,
        messagesById: props.messagesById,
        loaders: {
          loadAttachment: props.loadAttachment,
          loadThumbnail: props.loadThumbnail,
          loadVoiceMp3: props.loadVoiceMp3,
        },
        includeVideos: includeVideos.value,
        useOriginals: keepOriginals,
        voiceExtension: props.loadVoiceMp3 === undefined ? "wav" : "mp3",
        onProgress: (text) => {
          exportProgress.value = text;
        },
      });
      exportNotice.value =
        result.missingSummary === null
          ? null
          : warnNotice(`已导出，但有 ${result.missingSummary}没能带上。`);
      sheetOpen.value = false;
      selection.exit();
      return;
    }
    // 导出开始瞬间冻结主题快照，防止异步取附件或逐片光栅化期间跨标签/系统切主题导致高度偏移或样式分裂。
    const snapshotTheme = currentDocumentTheme();
    const snapshotScheme = getThemeDefinition(snapshotTheme).scheme;
    // 先解字节并预热异步 ExportDocument，再挂进文档：组件内部是异步取图的，没有「渲染完了」这个信号。
    const [preloaded, renderMod, exportDocMod] = await Promise.all([
      preloadAttachments(messages, {
        loadAttachment: props.loadAttachment,
        loadThumbnail: props.loadThumbnail,
        useOriginals: keepOriginals,
      }),
      import("@/lib/exportDocument/render"),
      loadExportDocument(),
    ]);
    exportDocComp.value = exportDocMod.default;
    exportCache.value = preloaded;
    exportMessages.value = messages;
    await nextTick();
    const rawNode = exportDocRef.value?.$el;
    const node = rawNode instanceof HTMLElement ? rawNode : undefined;
    if (node === undefined) throw new Error("export document did not mount");
    node.dataset.theme = snapshotTheme;
    node.dataset.colorScheme = snapshotScheme;
    // 等的不只是解码：组件要等字节到手才把 `<img>` 放进 DOM，
    // 而那是 `onMounted` 之后的事（这一条是 e2e 抓到的）。
    // 按消息分账地等每一张该出现的图，头像不算数（评审 P1）。
    const unplaced = await renderMod.waitForExportMedia(node, {
      expected: expectedInlineMedia(messages, exportCache.value),
      timeoutMs: 8_000,
    });
    const base = exportFileBaseName(props.conversation?.display_name ?? "", new Date());
    exportNotice.value =
      format === "bundle"
        ? await exportAsBundle(node, messages, base, keepOriginals, snapshotTheme)
        : await exportAsImages(node, base, unplaced, snapshotTheme);
    sheetOpen.value = false;
    selection.exit();
  } catch {
    exportError.value = "导出没能完成，请再试一次。";
    exportNotice.value = warnNotice("导出没能完成，请再试一次。");
  } finally {
    exportMessages.value = null;
    exportCache.value = new Map();
    exportBusy.value = false;
    exportProgress.value = null;
  }
};

/** 少了几张图的那句话。修得好的不吵，修不好的必须讲。 */
const missingNote = (missing: number): TranscriptNotice | null =>
  missing === 0 ? null : warnNotice(`已导出，但有 ${String(missing)} 张图片没能带上。`);

/**
 * 网页（压缩包）：网页 + `附件/`（PSU-2.179，原型 `zip-export.html` 经用户确认）。
 *
 * 1. 按清单取附件字节——预加载时已经取到的图直接复用，不重复下载；本机缓存被清掉的，
 *    接口自己会回源现解一份（「导出前先补取」就是这一步）。
 * 2. 屏外文档的克隆里把附件改成 `附件/` 下的相对地址，带上查看脚本。
 * 3. 打成 zip 下载。
 *
 * 返回要向用户说的那句话：全都带上了就不吵；缺了什么按类说清楚。
 */
const exportAsBundle = async (
  node: HTMLElement,
  messages: readonly RenderMessage[],
  base: string,
  keepOriginals: boolean,
  theme: ThemeId,
): Promise<TranscriptNotice | null> => {
  const plan = planBundle(messages, {
    includeVideos: includeVideos.value,
    useOriginals: keepOriginals,
    voiceExtension: props.loadVoiceMp3 === undefined ? "wav" : "mp3",
  });
  const cached = exportCache.value;
  const fromCache =
    (load: (id: string) => Promise<Blob>) =>
    (id: string): Promise<Blob> => {
      const blob = cached.get(id);
      return blob === undefined ? load(id) : Promise.resolve(blob);
    };
  const thumbnail = props.loadThumbnail;
  const fetched = await fetchBundle(
    plan,
    {
      loadAttachment: fromCache(props.loadAttachment),
      loadThumbnail: thumbnail === undefined ? undefined : fromCache(thumbnail),
      loadVoiceMp3: props.loadVoiceMp3,
    },
    {
      useOriginals: keepOriginals,
      onProgress: (done, total) => {
        exportProgress.value = `正在取附件 ${String(done)}/${String(total)}…`;
      },
    },
  );
  exportProgress.value = "正在打包…";
  const durations = new Map<string, number | null>();
  for (const message of messages) {
    for (const attachment of message.attachments) {
      durations.set(attachment.id, attachment.duration_ms ?? null);
    }
  }
  let inlineFailed = 0;
  const [renderMod, bundleDomMod] = await Promise.all([
    import("@/lib/exportDocument/render"),
    import("@/lib/exportDocument/bundleDom"),
  ]);
  const html = await renderMod.serializeExportDocument({
    node,
    title: props.conversation?.display_name ?? "聊天记录",
    messageCount: messages.length,
    styleSheets: renderMod.documentStyleSheets(),
    theme,
    // 表情与头像仍嵌在网页里；附件图在包里，不经过这一步。
    toDataUrl: (src, width) => renderMod.blobSrcToDataUrl(src, width, { keepOriginal: keepOriginals }),
    generatedAt: new Date(),
    onReport: (report) => {
      inlineFailed += report.failed;
    },
    bundle: {
      probe: BUNDLE_PROBE_PATH,
      rewrite: (clone) => {
        bundleDomMod.rewriteForBundle(clone, {
          paths: new Map(fetched.fetched.map((item) => [item.entry.attachmentId, item.path])),
          missing: fetched.missingIds,
          excludedVideos: new Set(plan.excludedVideos),
          durations,
        });
      },
    },
  });
  downloadBlob(await packBundle(base, html, fetched.fetched), `${base}.zip`);
  const lacking = { ...fetched.missing };
  for (const kind of ["image", "audio", "video", "file"] as const) {
    lacking[kind] += plan.unavailable[kind];
  }
  // 画不成的动图表情、嵌不进去的头像/表情，也算「图片没带上」。
  lacking.image += inlineFailed + renderMod.undrawnStickerCount(node);
  const words = describeMissing(lacking);
  return words === null ? null : warnNotice(`已导出，但有 ${words}没能带上。`);
};

const exportAsImages = async (
  node: HTMLElement,
  base: string,
  unplaced: number,
  theme: ThemeId,
): Promise<TranscriptNotice | null> => {
  const [sliceMod, toImageMod, renderMod] = await Promise.all([
    import("@/lib/exportDocument/slice"),
    import("@/lib/exportDocument/toImage"),
    import("@/lib/exportDocument/render"),
  ]);
  // 页脚的高度要从每一片里让出来，否则加上它的那张图会越过画布上限。
  const slices = sliceMod.planSlices(
    toImageMod.measureRows(node),
    toImageMod.MAX_SLICE_HEIGHT - toImageMod.SLICE_FOOTER_HEIGHT,
  );
  const blobs = await toImageMod.renderSlices({
    node,
    slices,
    width: node.offsetWidth,
    caption: `和「${props.conversation?.display_name ?? "对方"}」的聊天记录`,
    render: toImageMod.defaultSliceRender(toImageMod.exportPaperColor(node)),
    theme,
  });
  const packed = await toImageMod.packSlices(blobs, base);
  downloadBlob(packed.blob, packed.fileName);
  // 切成了几张要说：文件名里有，但用户此刻看的是这句话。
  const sliced =
    blobs.length === 1 ? null : `太长了，已切成 ${String(blobs.length)} 张打包在一起。`;
  // 画不成的动图表情在长图上是一块白，html-to-image 不会替它报数。
  const missing = unplaced + renderMod.undrawnStickerCount(node);
  const lacking = missingNote(missing);
  if (lacking === null) return sliced === null ? null : { text: sliced, tone: "info" };
  return sliced === null ? lacking : { text: `${sliced}${lacking.text}`, tone: "warn" };
};

const canMergeLiveUpdates = (): boolean => !selection.active && !sheetOpen.value && !shareSheetOpen.value && !aiSheetOpen.value
  && !mediaViewerOpen.value && props.activeFileId === null && props.activeZoom === null
  && props.windowItems === null && followingLatest;
type ConversationAction = { id: string; label: string; description: string; icon: Component; group: string; disabled: boolean; run: (event: Event) => void };
const actionItems = computed<ConversationAction[]>(() => [
  ...(props.sourceRefreshAvailable ? [{ id: "refresh", label: "更新当前会话", description: props.sourceRefreshDisabled ? props.sourceFreshness ?? "更新准备中，请稍后再试" : "从微信补入这段聊天的新记录", icon: RefreshCw, group: "聊天记录", disabled: props.sourceRefreshDisabled, run: () => emit("refresh-source") }] : []),
  ...(props.searchAvailable ? [{ id: "search", label: "搜索聊天记录", description: "按关键词、日期定位消息", icon: Search, group: "聊天记录", disabled: false, run: () => emit("open-search") }] : []),
  ...(props.infoAvailable ? [{ id: "info", label: "查看会话资料", description: props.conversation?.is_group ? "查看群成员与会话信息" : "查看联系人与会话信息", icon: Info, group: "聊天记录", disabled: false, run: () => emit("open-info") }] : []),
  ...(mediaItems.value.length > 0 ? [{ id: "media", label: "浏览图片和视频", description: "连续查看已加载的图片与视频", icon: Images, group: "聊天记录", disabled: false, run: openFirstMedia }] : []),
  ...(selectableIds.value.size > 0 ? [{ id: "select", label: "选择几条消息", description: "选好后可保存文件或生成分享链接", icon: ListChecks, group: "保存与分享", disabled: false, run: beginSelection }] : []),
  ...(props.exportAvailable ? [{ id: "save", label: "保存聊天记录", description: "选择日期和格式，导出为文件", icon: Download, group: "保存与分享", disabled: false, run: () => emit("export") }] : []),
]);
const menuModel = computed<MenuItem[]>(() => ["聊天记录", "保存与分享"].map(group => ({ label: group,
  items: actionItems.value.filter(item => item.group === group).map(action => ({ id: action.id, label: action.label,
    disabled: action.disabled, command: (event: MenuItemCommandEvent) => { closeMore(); action.run(event.originalEvent); } })),
})).filter(group => group.items.length > 0));
const actionFor = (item: MenuItem): ConversationAction => actionItems.value.find(action => action.id === item.id)
  ?? { id: "", label: "", description: "", icon: Info, group: "", disabled: true, run: () => undefined };

defineExpose({ scrollToIndex, scrollToMessage, scrollToLatest, captureReadingPosition, canMergeLiveUpdates });
</script>

<template>
  <section
    ref="transcriptRoot"
    class="transcript"
    tabindex="-1"
    aria-label="消息转录"
  >
    <header
      v-if="conversation !== null"
      class="transcript-head"
      :class="{ 'has-source-refresh': sourceRefreshAvailable && conversation !== null }"
    >
      <button
        v-if="conversation !== null"
        class="transcript-icon transcript-back"
        type="button"
        aria-label="返回上一层"
        @click="emit('back')"
      >
        ←
      </button>
      <div class="transcript-title">
        <strong data-feedback-mask="conversation-name">{{ conversation.display_name }}</strong>
        <!-- 定位状态的回程路径只在标题下露一行小字，不再用通栏横幅打断阅读。 -->
        <button
          v-if="searchReturnAvailable"
          class="transcript-locate-return"
          type="button"
          @click="emit('return-to-search')"
        >
          已定位到搜索结果 · 返回搜索
        </button>
        <button
          v-else-if="windowItems !== null"
          class="transcript-locate-return"
          type="button"
          @click="emit('exit-window')"
        >
          上下文片段 · 返回完整会话
        </button>
      </div>
      <div
        v-if="sourceRefreshAvailable && conversation !== null"
        class="transcript-source-controls"
      >
        <slot name="refresh-action">
          <AppAction
            class="text-action transcript-source-refresh"
            data-conversation-action="refresh"
            type="button"
            :disabled="sourceRefreshDisabled"
            :title="sourceFreshness ?? undefined"
            @click="emit('refresh-source')"
          >
            更新当前会话
          </AppAction>
        </slot>
      </div>
      <div
        v-if="actionItems.length > 0 || (sourceRefreshAvailable && $slots['refresh-details'])"
        class="transcript-more-wrap"
        @keydown.esc="onMoreWrapEsc"
      >
        <button
          ref="moreTrigger"
          class="transcript-icon transcript-more"
          type="button"
          aria-label="更多操作"
          title="更多操作"
          aria-haspopup="dialog"
          :aria-controls="moreOpen ? `${menuId}-popover` : undefined"
          :aria-expanded="moreOpen"
          @click="toggleMore"
          @keydown.down.prevent="openMore"
        >
          <ChevronDown
            :size="16"
            aria-hidden="true"
          />
        </button>
        <Popover
          :id="`${menuId}-popover`"
          ref="morePanel"
          class="transcript-actions-popover"
          aria-label="会话操作"
          @show="moreOpen = true"
          @hide="moreOpen = false"
        >
          <div
            class="transcript-actions-content"
            tabindex="-1"
            autofocus
            @keydown.esc.stop.prevent="closeMore"
          >
            <div
              v-if="sourceRefreshAvailable && $slots['refresh-details']"
              class="transcript-refresh-details"
            >
              <slot
                name="refresh-details"
                :close="closeMore"
              />
            </div>
            <Menu
              class="transcript-menu"
              :model="menuModel"
              :pt="{ item: menuItemAttrs }"
              aria-label="会话操作"
            >
              <template #item="{ item, props: menuProps }">
                <a
                  v-bind="menuProps.action"
                  class="transcript-menu-entry"
                  :data-conversation-action="item.id === 'refresh' ? 'refresh-menu' : item.id === 'select' ? 'select' : undefined"
                  :aria-disabled="actionFor(item).disabled"
                >
                  <component
                    :is="actionFor(item).icon"
                    :size="18"
                    aria-hidden="true"
                  />
                  <span class="transcript-menu-copy">
                    <strong>{{ actionFor(item).label }}</strong>
                    <span :id="`${menuId}-${actionFor(item).id}-description`">{{ actionFor(item).description }}</span>
                  </span>
                </a>
              </template>
            </Menu>
          </div>
        </Popover>
      </div>
    </header>
    <slot name="freshness" />
    <slot name="anchor-banner" />

    <p
      v-if="errorText !== null"
      class="transcript-error"
      role="alert"
    >
      {{ errorText }}
    </p>

    <div
      v-if="conversation === null"
      class="transcript-empty transcript-empty-idle"
      role="img"
      aria-label="选择会话开始阅读"
    >
      <MessageCircle
        :size="80"
        :stroke-width="1"
        aria-hidden="true"
      />
    </div>

    <template v-else-if="windowItems !== null">
      <div class="transcript-stream">
        <div
          ref="windowScrollRef"
          class="transcript-scroll"
          role="region"
          tabindex="0"
          aria-label="聊天记录"
          @scroll="onWindowScroll"
          @wheel.passive="onUserWheel"
          @touchmove.passive="cancelFollowing"
          @pointerdown="onScrollPointer"
          @keydown="onScrollKey"
          @mousedown="marquee.onMouseDown"
          @click.capture="marquee.onClickCapture"
        >
          <div
            class="transcript-window-channel transcript-virtual"
            :style="{ height: `${String(totalSize)}px` }"
          >
            <div
              v-for="{ item, row } in virtualRows"
              :key="row.message.id"
              :ref="measureRow"
              :data-index="item.index"
              :style="{ transform: `translateY(${String(item.start)}px)` }"
              class="transcript-window-row"
              :data-message-id="row.message.id"
              @contextmenu="openRowMenu($event, row.message.id)"
              @touchstart.passive="startRowPress($event, row.message.id)"
              @touchend.passive="cancelRowPress"
              @touchmove.passive="cancelRowPress"
              @touchcancel.passive="cancelRowPress"
              @click.capture="onRowClickCapture($event, row.message.id)"
            >
              <div
                v-if="row.dateLabel !== null"
                class="date-chip"
              >
                {{ row.dateLabel }}
              </div>
              <MessageTypeRenderer
                :message="row.message"
                :reply-preview="replyPreviewFor(row.message.reply_to_id, messagesById)"
                :highlighted="row.message.id === highlightedId"
                :semantic-range="anchorRangeIds.has(row.message.id)"
                :highlight-query="
                  row.message.id === (highlightQueryMessageId !== undefined ? highlightQueryMessageId : highlightedId)
                    ? (highlightQuery ?? undefined)
                    : undefined
                "
                :show-sender-name="senderNamesShown"
                :selection-active="selection.active"
                :selected="selection.isPicked(row.message.id)"
                :selectable="selectableIds.has(row.message.id)"
                :load-attachment="loadAttachment"
                :load-thumbnail="loadThumbnail"
                :resolve-attachment="resolveAttachment"
                :sticker-fetch-available="stickerFetchAvailable"
                :zoom="activeZoom"
                :counterpart-name="counterpartName"
                :member-name="memberName"
                @jump-to-reply="emit('jump-to-reply', $event)"
                @retry-attachment="emit('retry-attachment', $event)"
                @enable-sticker-fetch="emit('enable-sticker-fetch')"
                @open-media="openMedia"
                @open-file="openFilePreview"
                @open-record="emit('open-record', $event)"
                @open-zoom="emit('open-zoom-layer', $event)"
                @close-zoom="emit('close-zoom-layer')"
              />
              <TranscriptTouchActions
                v-if="rowMenu?.touch && rowMenu.id === row.message.id"
                :selectable="selectableIds.has(row.message.id)"
                :self="row.message.is_self === true"
                @copy="copyOne(row.message.id)"
                @select="enterSelection(row.message.id)"
                @close="closeRowMenu"
              />
            </div>
          </div>
        </div>
        <p
          v-if="windowFetchingMore"
          class="transcript-hint transcript-loading-top"
          role="status"
        >
          正在加载更早消息……
        </p>
        <p
          v-if="windowFetchingNewer"
          class="transcript-hint transcript-loading-bottom"
          role="status"
        >
          正在加载更新消息……
        </p>
      </div>
    </template>

    <p
      v-else-if="loading"
      class="transcript-hint"
    >
      正在加载消息……
    </p>
    <div
      v-else-if="rows.length === 0"
      class="transcript-empty"
    >
      <strong>这个会话还没有归档消息</strong>
    </div>
    <template v-if="conversation !== null && rows.length > 0 && windowItems === null">
      <div
        v-show="windowItems === null"
        class="transcript-stream"
      >
        <p
          v-show="fetchingMore"
          class="transcript-hint transcript-loading-top"
        >
          正在加载更早消息……
        </p>
        <p
          v-if="fetchingNewer"
          class="transcript-hint transcript-loading-top"
          role="status"
        >
          正在加载较新消息……
        </p>
        <p
          v-if="pagingError !== null"
          class="transcript-error"
          role="alert"
        >
          {{ pagingError }}
          <AppAction
            type="button"
            @click="emit('retry-page')"
          >
            重试
          </AppAction>
        </p>
        <p
          v-show="!fetchingMore && !hasMore && importActive"
          class="transcript-hint transcript-loading-top"
          role="status"
          data-testid="import-boundary-hint"
        >
          更早的消息仍在导入，稍后回来可以看到更多。
        </p>
        <div
          v-show="!loading"
          ref="scrollRef"
          class="transcript-scroll"
          role="region"
          tabindex="0"
          aria-label="聊天记录"
          @scroll="onScroll"
          @wheel.passive="onUserWheel"
          @touchmove.passive="cancelFollowing"
          @pointerdown="onScrollPointer"
          @keydown="onScrollKey"
          @mousedown="marquee.onMouseDown"
          @click.capture="marquee.onClickCapture"
        >
          <div
            class="transcript-virtual transcript-reading-channel"
            :style="{ height: `${String(totalSize)}px` }"
          >
            <div
              v-for="{ item, row } in virtualRows"
              :key="row.message.id"
              :ref="measureRow"
              :data-index="item.index"
              :data-message-id="row.message.id"
              class="transcript-row"
              :style="{ transform: `translateY(${String(item.start)}px)` }"
              @contextmenu="openRowMenu($event, row.message.id)"
              @touchstart.passive="startRowPress($event, row.message.id)"
              @touchend.passive="cancelRowPress"
              @touchmove.passive="cancelRowPress"
              @touchcancel.passive="cancelRowPress"
              @click.capture="onRowClickCapture($event, row.message.id)"
            >
              <div
                v-if="row.dateLabel !== null"
                class="date-chip"
              >
                {{ row.dateLabel }}
              </div>
              <MessageTypeRenderer
                :message="row.message"
                :reply-preview="replyPreviewFor(row.message.reply_to_id, messagesById)"
                :highlighted="row.message.id === highlightedId"
                :semantic-range="anchorRangeIds.has(row.message.id)"
                :highlight-query="
                  row.message.id === (highlightQueryMessageId !== undefined ? highlightQueryMessageId : highlightedId)
                    ? (highlightQuery ?? undefined)
                    : undefined
                "
                :show-sender-name="senderNamesShown"
                :selection-active="selection.active"
                :selected="selection.isPicked(row.message.id)"
                :selectable="selectableIds.has(row.message.id)"
                :load-attachment="loadAttachment"
                :load-thumbnail="loadThumbnail"
                :resolve-attachment="resolveAttachment"
                :sticker-fetch-available="stickerFetchAvailable"
                :zoom="activeZoom"
                :counterpart-name="counterpartName"
                :member-name="memberName"
                @jump-to-reply="emit('jump-to-reply', $event)"
                @retry-attachment="emit('retry-attachment', $event)"
                @enable-sticker-fetch="emit('enable-sticker-fetch')"
                @open-media="openMedia"
                @open-file="openFilePreview"
                @open-record="emit('open-record', $event)"
                @open-zoom="emit('open-zoom-layer', $event)"
                @close-zoom="emit('close-zoom-layer')"
              />
              <TranscriptTouchActions
                v-if="rowMenu?.touch && rowMenu.id === row.message.id"
                :selectable="selectableIds.has(row.message.id)"
                :self="row.message.is_self === true"
                @copy="copyOne(row.message.id)"
                @select="enterSelection(row.message.id)"
                @close="closeRowMenu"
              />
            </div>
          </div>
        </div>
      </div>
    </template>
    <!-- 与提示同一个取法：零高度的一层钉在滚动区底边，完整转录与定位窗口共用，
         多选底栏出来时按钮浮在底栏上方，不会压在「复制」上（PSU-2.330）。 -->
    <div
      v-if="scrollToBottomVisible"
      class="scroll-to-bottom-layer"
    >
      <button
        class="scroll-to-bottom"
        type="button"
        aria-label="跳至最新消息"
        :title="latestError ?? '跳至最新消息'"
        :disabled="latestLoading"
        :aria-busy="latestLoading"
        @click="requestLatest"
      >
        {{ latestLoading ? '正在加载最新…' : latestError !== null ? '加载失败，重试 ↓' : '跳至最新 ↓' }}
      </button>
      <span
        class="latest-jump-status"
        role="status"
      >{{ latestLoading ? '正在加载最新记录' : latestError }}</span>
    </div>
    <TranscriptTaskSheet
      v-if="selection.active && (sheetOpen || shareSheetOpen || aiSheetOpen)"
      :label="
        shareSheetOpen
          ? '分享选中的消息'
          : aiSheetOpen
            ? aiSheetMode === 'first-copied'
              ? '已复制 AI 引用'
              : '复制给 AI'
            : '选择导出格式'
      "
      :busy="exportBusy || shareBusy || aiBusy"
      :fallback-focus="transcriptRoot"
      @close="closeTaskSheet"
    >
      <template #default="{ close }">
        <ExportFormatSheet
          v-if="sheetOpen"
          :format="exportFormat"
          :use-originals="useOriginals"
          :plan="bundlePlan"
          :include-videos="includeVideos"
          :voice-as-mp3="loadVoiceMp3 !== undefined"
          :progress="exportProgress"
          :count="pickedMessages.length"
          :image-count="pickedImageCount"
          :conversation-name="conversation?.display_name ?? ''"
          :busy="exportBusy"
          :error="exportError"
          @update:format="exportFormat = $event"
          @update:use-originals="useOriginals = $event"
          @update:include-videos="includeVideos = $event"
          @confirm="runExport"
          @close="close"
        />
        <ShareSheet
          v-else-if="shareSheetOpen"
          :count="shareMessages.length"
          :freshness-note="shareSourceNote"
          :conversation-name="conversation?.display_name ?? ''"
          :state="shareState === 'not_configured' ? 'not_configured' : 'available'"
          :plan="sharePlan"
          :image-count="pickedImageCount"
          :expires-in-days="shareExpiry"
          :hide-names="shareHideNames"
          :use-originals="shareUseOriginals"
          :busy="shareBusy"
          :progress="shareProgress"
          :error="shareError"
          :result="shareResult"
          :configure-path="sharePairingPath"
          @update:expires-in-days="shareExpiry = $event"
          @update:hide-names="shareHideNames = $event"
          @update:use-originals="shareUseOriginals = $event"
          @confirm="runShareNow"
          @close="close"
        />
        <section
          v-else-if="aiSheetOpen"
          class="ai-sheet"
          role="region"
          :aria-label="aiSheetMode === 'first-copied' ? '已复制 AI 引用' : '复制给 AI'"
          :aria-busy="aiBusy"
        >
          <header class="ai-sheet-head">
            <span
              class="ai-sheet-badge"
              :class="{ 'is-safe': aiSheetMode === 'first-copied' }"
              aria-hidden="true"
            >
              <Check
                v-if="aiSheetMode === 'first-copied'"
                :size="15"
                :stroke-width="2.4"
              />
              <ShieldCheck
                v-else-if="aiSheetMode === 'unauthorized'"
                :size="15"
              />
              <Plug
                v-else
                :size="15"
              />
            </span>
            <div class="ai-sheet-title">
              <strong>{{ aiSheetMode === "first-copied" ? "已复制 AI 引用" : "复制给 AI" }}</strong>
              <span
                class="ai-sheet-conv"
                data-feedback-mask="conversation-name"
              >{{ conversation?.display_name ?? "" }}</span>
            </div>
            <button
              type="button"
              class="ai-sheet-close"
              aria-label="关闭面板"
              :disabled="aiBusy"
              @click="close"
            >
              ✕
            </button>
          </header>
          <template v-if="aiSheetMode === 'first-copied'">
            <div
              class="ai-guide-stage"
              data-testid="ai-first-guide-visual"
            >
              <div class="ai-guide-window">
                <div class="ai-guide-chrome">
                  <span class="ai-guide-chrome-left">
                    <span
                      class="ai-guide-dots"
                      aria-hidden="true"
                    >
                      <i />
                      <i />
                      <i />
                    </span>
                    <span class="ai-guide-app">Codex · Claude · Cursor</span>
                  </span>
                  <span class="ai-guide-mcp-badge">
                    <span
                      class="ai-guide-dot"
                      aria-hidden="true"
                    />
                    <Plug
                      :size="12"
                      aria-hidden="true"
                    />
                    <span>需绑定聊册 MCP</span>
                  </span>
                </div>
                <div class="ai-guide-canvas">
                  <div class="ai-guide-composer">
                    <div class="ai-guide-composer-body">
                      <span class="ai-guide-step-tag">
                        <ClipboardPaste
                          :size="12"
                          aria-hidden="true"
                        />
                        <span>粘贴引用并补充要求</span>
                      </span>
                      <div class="ai-guide-pasted">
                        <div class="ai-guide-ref-line">
                          <span>已选消息引用</span>
                          <code class="ai-guide-id-chip">selection_id</code>
                        </div>
                        <div class="ai-guide-prompt-line">
                          <span>按我的要求处理：</span>
                          <strong class="ai-guide-typed">帮我总结讨论结论</strong>
                          <span
                            class="ai-guide-caret"
                            aria-hidden="true"
                          />
                        </div>
                      </div>
                    </div>
                    <span
                      class="ai-guide-send-icon"
                      aria-hidden="true"
                    >
                      <ArrowUp :size="14" />
                    </span>
                  </div>
                  <div
                    class="ai-guide-connector"
                    aria-hidden="true"
                  >
                    <ArrowDown :size="13" />
                  </div>
                  <div class="ai-guide-mcp-result">
                    <Sparkles
                      :size="13"
                      aria-hidden="true"
                    />
                    <span>AI 通过聊册 MCP 自动读取选中消息</span>
                    <Check
                      :size="13"
                      :stroke-width="2.4"
                      aria-hidden="true"
                    />
                  </div>
                </div>
              </div>
            </div>
            <div class="ai-guide-cards">
              <button
                data-feedback-action="前往设置开启 MCP"
                type="button"
                class="ai-option-card"
                data-testid="ai-first-guide-settings-btn"
                :disabled="aiBusy"
                @click="goToAgentAccessSettings"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <Plug :size="16" />
                </span>
                <span class="ai-option-copy">
                  <strong>还没绑定 MCP？</strong>
                  <small>去设置接入</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
              <button
                data-feedback-action="改用 Markdown 导出"
                type="button"
                class="ai-option-card"
                data-testid="ai-first-guide-export-btn"
                :disabled="aiBusy"
                @click="switchAiToMarkdownExport"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <FileText :size="16" />
                </span>
                <span class="ai-option-copy">
                  <strong>不支持 MCP？</strong>
                  <small>导出 Markdown</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
            </div>
            <footer class="ai-guide-footer">
              <label class="ai-guide-remember">
                <input
                  v-model="aiGuideDontShowAgain"
                  type="checkbox"
                  data-testid="ai-first-guide-remember"
                >
                <span>下次直接复制，不再提示</span>
              </label>
              <button
                data-feedback-action="确认不再提示 AI 引用指引"
                type="button"
                class="ai-sheet-go ai-guide-done"
                data-testid="ai-first-guide-ack-btn"
                :disabled="aiBusy"
                @click="acknowledgeAiMcpGuide"
              >
                知道了
              </button>
            </footer>
          </template>
          <template v-else-if="aiSheetMode === 'unauthorized'">
            <div class="ai-sheet-status">
              <ShieldCheck
                :size="15"
                aria-hidden="true"
              />
              <span>该会话尚未授权给 AI 工具</span>
            </div>
            <ServerManagementFields
              v-if="aiNeedsReauth"
              ref="aiReauthFields"
              :disabled="aiBusy"
              autofocus
              :description="`授权${aiChatTargetLabel}前需先确认身份。`"
              @submit="authorizeConversationAndCopyAi"
            />
            <p
              v-if="aiBlockedMessage !== null"
              class="ai-sheet-error"
              role="alert"
              data-testid="ai-blocked-reason"
            >
              {{ aiBlockedMessage }}
            </p>
            <p
              v-else-if="aiError !== null"
              class="ai-sheet-error"
              role="alert"
            >
              {{ aiError }}
            </p>
            <div class="ai-sheet-actions">
              <button
                v-if="aiGrantPlan?.kind === 'blocked'"
                data-feedback-action="前往设置开启 MCP"
                type="button"
                class="ai-option-card is-primary"
                data-testid="ai-blocked-settings-btn"
                :disabled="aiBusy"
                @click="goToAgentAccessSettings"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <Plug :size="16" />
                </span>
                <span class="ai-option-copy">
                  <strong>前往设置处理</strong>
                  <small>调整授权状态后再试</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
              <button
                v-else
                data-feedback-action="授权并复制 AI 引用"
                type="button"
                class="ai-option-card is-primary"
                data-testid="ai-authorize-copy-btn"
                :disabled="aiBusy"
                :aria-busy="aiBusy"
                @click="authorizeConversationAndCopyAi"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <Sparkles :size="16" />
                </span>
                <span class="ai-option-copy">
                  <ButtonProgress :busy="aiBusy">
                    <strong>{{ aiNeedsReauth ? `确认身份并授权${aiChatTargetLabel}` : `授权${aiChatTargetLabel}并复制 AI 引用` }}</strong>
                  </ButtonProgress>
                  <small>授权后即可一键复制引用</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
              <button
                data-feedback-action="改用多选导出"
                type="button"
                class="ai-option-card"
                data-testid="ai-fallback-export-btn"
                :disabled="aiBusy"
                @click="switchAiToMarkdownExport"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <FileText :size="16" />
                </span>
                <span class="ai-option-copy">
                  <strong>不授权，改用多选导出</strong>
                  <small>仅导出当前选中的消息</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
            </div>
          </template>
          <template v-else>
            <div class="ai-sheet-status">
              <Plug
                :size="15"
                aria-hidden="true"
              />
              <span>{{ agentAccessAvailable ? "MCP 尚未开启" : "当前后端暂不支持 MCP" }}</span>
            </div>
            <div class="ai-sheet-actions">
              <button
                data-feedback-action="改用 Markdown 导出"
                type="button"
                class="ai-option-card is-primary"
                data-testid="ai-markdown-export-btn"
                :disabled="aiBusy"
                @click="switchAiToMarkdownExport"
              >
                <span
                  class="ai-option-icon"
                  aria-hidden="true"
                >
                  <FileText :size="16" />
                </span>
                <span class="ai-option-copy">
                  <strong>改用 Markdown 导出</strong>
                  <small>适配 AI / Obsidian，不写导出历史</small>
                </span>
                <ChevronRight
                  class="ai-option-chevron"
                  :size="16"
                  aria-hidden="true"
                />
              </button>
              <div
                v-if="!selectionHasMedia || agentAccessAvailable"
                class="ai-guide-cards"
                :class="{ 'is-single': selectionHasMedia || !agentAccessAvailable }"
              >
                <button
                  v-if="!selectionHasMedia"
                  data-feedback-action="直接复制纯文本"
                  type="button"
                  class="ai-option-card"
                  data-testid="ai-plain-copy-btn"
                  :disabled="aiBusy"
                  @click="copyPlainTextFromAiGuide"
                >
                  <span
                    class="ai-option-icon"
                    aria-hidden="true"
                  >
                    <Copy :size="16" />
                  </span>
                  <span class="ai-option-copy">
                    <strong>直接复制纯文本</strong>
                    <small>粘贴到任意对话框</small>
                  </span>
                  <ChevronRight
                    class="ai-option-chevron"
                    :size="16"
                    aria-hidden="true"
                  />
                </button>
                <button
                  v-if="agentAccessAvailable"
                  data-feedback-action="前往设置开启 MCP"
                  type="button"
                  class="ai-option-card"
                  data-testid="ai-open-settings-btn"
                  :disabled="aiBusy"
                  @click="goToAgentAccessSettings"
                >
                  <span
                    class="ai-option-icon"
                    aria-hidden="true"
                  >
                    <Plug :size="16" />
                  </span>
                  <span class="ai-option-copy">
                    <strong>前往设置开启 MCP</strong>
                    <small>开启后支持引用读取</small>
                  </span>
                  <ChevronRight
                    class="ai-option-chevron"
                    :size="16"
                    aria-hidden="true"
                  />
                </button>
              </div>
            </div>
          </template>
        </section>
      </template>
    </TranscriptTaskSheet>
    <!-- 零高度的一层：提示浮在它上面，底栏在时浮在底栏上方，不在时浮在转录底边上方。 -->
    <div class="transcript-toast-layer">
      <div
        v-if="exportNotice !== null"
        class="transcript-toast"
        :class="{ 'is-info': exportNotice.tone === 'info' }"
        role="status"
        @mouseenter="noticeDismissal.pause"
        @mouseleave="noticeDismissal.resume"
      >
        <span>{{ exportNotice.text }}</span>
        <button
          type="button"
          class="transcript-toast-close"
          aria-label="关闭提示"
          @click="noticeDismissal.dismiss"
        >
          ✕
        </button>
      </div>
    </div>
    <!-- 顶栏在多选态下**原样不动**（PC 微信就是这样），退出只有这一条 ✕ 的路，
         「已选 N 条」跟着「导出」按钮走。完整转录与定位窗口共用这一条。 -->
    <TranscriptSelectionDock
      v-if="selection.active"
      :count="pickedMessages.length"
      :has-media="saveMediaReady"
      :show-save-media="saveMediaReady"
      :busy="exportBusy || shareBusy || aiBusy"
      :can-share="canShare"
      @export="openExportSheet"
      @share="openShareSheet"
      @copy-ai="runCopyForAi"
      @copy="copySelection"
      @range="selection.selectRange(loadedOrder, selectableIds)"
      @exit="selection.exit()"
    />
    <!-- 右键/长按那张菜单：开在光标处（交互第二版）。「多选」仍是这个功能的入口之一，
         另一个是在空白处直接拉框。 -->
    <div
      v-if="rowMenu !== null && !rowMenu.touch"
      ref="rowMenuRef"
      class="row-menu"
      role="menu"
      aria-label="消息操作"
      :style="rowMenuStyle"
      @contextmenu.prevent
      @keydown="onRowMenuKeydown"
    >
      <button
        data-feedback-action="复制消息"
        type="button"
        role="menuitem"
        data-row-action="copy"
        @click="copyOne(rowMenu.id)"
      >
        复制
      </button>
      <button
        data-feedback-action="多选"
        type="button"
        role="menuitem"
        data-row-action="select"
        :disabled="!selectableIds.has(rowMenu.id)"
        @click="enterSelection(rowMenu.id)"
      >
        多选
      </button>
    </div>
    <div
      v-if="marquee.boxStyle.value !== null"
      class="transcript-marquee"
      aria-hidden="true"
      :style="marquee.boxStyle.value"
    />
    <!-- 屏外那份完整渲染的导出文档（PSU-2.168）。
         **不能 display:none**：不在文档里读到的计算样式全是默认值，
         收出来会是一张白纸。 -->
    <Teleport to="body">
      <div
        v-if="exportMessages !== null"
        data-feedback-mask="message-body"
        class="export-offscreen"
        aria-hidden="true"
      >
        <component
          :is="exportDocComp"
          v-if="exportDocComp !== null"
          ref="exportDocRef"
          :messages="exportMessages"
          :show-sender-names="senderNamesShown"
          :load-attachment="exportLoader"
          :expand-records="exportFormat === 'image'"
        />
      </div>
    </Teleport>
    <MediaViewer
      v-if="mediaViewerMounted"
      :open="mediaViewerOpen"
      :items="mediaItems"
      :initial-index="mediaViewerIndex"
      :load-attachment="loadAttachment"
      :load-thumbnail="loadThumbnail"
      :scope-notice="mediaScopeNotice"
      @close="closeMedia"
    />
    <FilePreviewViewer
      v-if="filePreviewMounted"
      :open="filePreview !== null"
      :attachment="filePreview?.attachment ?? null"
      :sender-name="filePreview?.senderName ?? ''"
      :created-at="filePreview?.createdAt ?? null"
      :load-attachment="loadAttachment"
      @close="closeFilePreview"
      @download="downloadFromPreview"
    />
  </section>
</template>

<style scoped>
.ai-sheet {
  padding: 20px 24px 22px;
  background: var(--surface);
}

.ai-sheet-head {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  padding-right: 44px;
}

.ai-sheet-badge {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: none;
  border: 1px solid var(--rule);
  border-radius: 9px;
  background: var(--surface-sunken);
  color: var(--ink-soft);
}

.ai-sheet-badge.is-safe {
  border-color: var(--safe-border);
  background: var(--safe-bg);
  color: var(--accent-ink);
}

.ai-sheet-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.ai-sheet-title strong {
  flex: none;
  color: var(--ink-strong);
  font-size: 16px;
}

.ai-sheet-conv {
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-sheet-close {
  position: absolute;
  top: 50%;
  right: -6px;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  border-radius: var(--radius-btn);
  background: none;
  color: var(--ink-faint);
  font: inherit;
  transform: translateY(-50%);
  cursor: pointer;
}

.ai-sheet-close:hover {
  background: var(--hover-tint);
  color: var(--ink);
}

.ai-sheet-status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin-top: 12px;
  padding: 6px 11px;
  border: 1px solid var(--rule-soft);
  border-radius: 999px;
  background: var(--surface-sunken);
  color: var(--ink-soft);
  font-size: 12.5px;
  font-weight: 500;
}

.ai-sheet-error {
  margin: 10px 0 0;
  color: var(--danger);
  font-size: 13px;
}

.ai-guide-stage {
  margin-top: 14px;
  padding: 12px;
  border: 1px solid var(--rule-soft);
  border-radius: var(--radius-card);
  background: var(--surface-sunken);
}

.ai-guide-window {
  overflow: hidden;
  border: 1px solid var(--rule);
  border-radius: 10px;
  background: var(--surface-pop);
  box-shadow: var(--shadow-sm);
}

.ai-guide-chrome {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--rule-soft);
  background: var(--surface);
}

.ai-guide-chrome-left {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ai-guide-dots {
  display: inline-flex;
  gap: 4px;
}

.ai-guide-dots i {
  display: block;
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--rule-strong);
}

.ai-guide-app {
  color: var(--ink-faint);
  font-size: 11.5px;
  font-weight: 500;
}

.ai-guide-mcp-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--safe-border);
  border-radius: 999px;
  background: var(--safe-bg);
  color: var(--accent-ink);
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}

.ai-guide-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--accent);
}

.ai-guide-canvas {
  display: grid;
  gap: 8px;
  padding: 12px;
}

.ai-guide-composer {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--rule);
  border-radius: 9px;
  background: var(--surface);
}

.ai-guide-composer-body {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.ai-guide-step-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--ink-faint);
  font-size: 11.5px;
}

.ai-guide-pasted {
  display: grid;
  gap: 4px;
  padding: 7px 10px;
  border-left: 2.5px solid var(--accent-solid);
  border-radius: 0 6px 6px 0;
  background: var(--picked-bg);
}

.ai-guide-ref-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  color: var(--ink-soft);
  font-size: 11.5px;
}

.ai-guide-id-chip {
  padding: 1px 6px;
  border: 1px solid var(--rule);
  border-radius: 4px;
  background: var(--surface-pop);
  color: var(--accent-ink);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
}

.ai-guide-prompt-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.45;
}

.ai-guide-typed {
  color: var(--ink-strong);
  font-weight: 600;
}

.ai-guide-caret {
  display: inline-block;
  width: 1.5px;
  height: 14px;
  margin-left: 2px;
  border-radius: 1px;
  background: var(--accent-solid);
  animation: ai-caret-blink 1.2s steps(2, start) infinite;
}

@keyframes ai-caret-blink {
  0%,
  49% {
    opacity: 1;
  }
  50%,
  100% {
    opacity: 0;
  }
}

.ai-guide-send-icon {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 999px;
  background: var(--accent-solid);
  color: var(--on-accent);
}

.ai-guide-connector {
  display: grid;
  place-items: center;
  margin: -2px 0;
  color: var(--ink-faint);
}

.ai-guide-mcp-result {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 7px 12px;
  border: 1px dashed var(--safe-border);
  border-radius: 8px;
  background: var(--safe-bg);
  color: var(--accent-ink);
  font-size: 12px;
  font-weight: 600;
}

.ai-sheet-actions {
  display: grid;
  gap: 10px;
  margin-top: 14px;
}

.ai-guide-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 12px;
}

.ai-sheet-actions .ai-guide-cards {
  margin-top: 0;
}

.ai-guide-cards.is-single {
  grid-template-columns: minmax(0, 1fr);
}

.ai-option-card {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 54px;
  padding: 10px 12px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-btn);
  background: var(--surface-pop);
  color: var(--ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.ai-option-card:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.ai-option-card:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.ai-option-card:hover:not(:disabled) {
  border-color: var(--rule-strong);
  background: var(--hover-tint);
}

.ai-option-icon {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  flex: none;
  border-radius: 8px;
  background: var(--surface-sunken);
  color: var(--ink-soft);
}

.ai-option-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.ai-option-copy strong {
  color: var(--ink-strong);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.3;
}

.ai-option-copy small {
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.35;
}

.ai-option-chevron {
  margin-left: auto;
  flex: none;
  color: var(--ink-faint);
}

.ai-option-card.is-primary {
  border-color: var(--accent-solid);
  background: var(--accent-solid);
  color: var(--on-accent);
}

.ai-option-card.is-primary:hover:not(:disabled) {
  border-color: var(--accent-hover);
  background: var(--accent-hover);
}

.ai-option-card.is-primary .ai-option-icon {
  background: rgb(255 255 255 / 0.16);
  color: var(--on-accent);
}

.ai-option-card.is-primary .ai-option-copy strong {
  color: var(--on-accent);
}

.ai-option-card.is-primary .ai-option-copy small {
  color: var(--on-accent);
  opacity: 0.88;
}

.ai-option-card.is-primary .ai-option-chevron {
  color: var(--on-accent);
  opacity: 0.85;
}

.ai-guide-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--rule-soft);
}

.ai-guide-remember {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  color: var(--ink-soft);
  font-size: 13px;
  cursor: pointer;
}

.ai-guide-remember input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--accent-solid);
  cursor: pointer;
}

.ai-sheet-go {
  min-height: 44px;
  padding: 0 24px;
  border: 0;
  border-radius: var(--radius-btn);
  background: var(--accent-solid);
  color: var(--on-accent);
  font: inherit;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}

.ai-sheet-go:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.ai-sheet-go:hover:not(:disabled) {
  background: var(--accent-hover);
}

.ai-guide-done {
  min-width: 108px;
}

@media (prefers-reduced-motion: reduce) {
  .ai-guide-caret {
    animation: none;
  }
}

@media (max-width: 34rem) {
  .ai-sheet {
    padding: 16px 16px 18px;
  }

  .ai-guide-cards {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
