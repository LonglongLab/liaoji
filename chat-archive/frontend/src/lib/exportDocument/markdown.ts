import type { AttachmentSummary } from "@/api/archiveApi";
import { downloadBlob } from "@/lib/filePreview/download";
import {
  mergedForwardCopyText,
  mergedForwardFlatItems,
  mergedForwardItemSummary,
  type AppCard,
} from "@/lib/mergedForward";
import { replyPreviewFor, type RenderMessage } from "@/lib/transcript";
import { formatDateTimeSeparator } from "@/utils/time";

import {
  describeMissing,
  fetchBundle,
  planBundle,
  type BundleKind,
  type BundleLoaders,
  type BundlePlan,
} from "./bundle";
import { exportFileBaseName } from "./document";

export const MARKDOWN_DOC_NAME = "聊天记录.md";
export const MARKDOWN_MISSING_NAME = "未包含媒体.txt";

const KIND_LABELS: Record<AttachmentSummary["kind"], string> = {
  image: "图片",
  audio: "语音",
  video: "视频",
  file: "文件",
  emoji: "动画表情",
  unknown: "附件",
};

const CARD_KIND_LABELS: Record<AppCard["kind"], string> = {
  merged_forward: "聊天记录",
  link: "链接",
  image: "图片",
  voice: "语音",
  video: "视频",
  miniprogram: "小程序",
  channel: "视频号",
  location: "位置",
  business_card: "名片",
  voip: "通话",
  file: "文件",
  quote: "引用",
  transfer: "转账",
  redpacket: "红包",
  group_payment: "群收款",
  pat: "拍一拍",
  card: "卡片",
};

const senderLabel = (message: RenderMessage): string => {
  if (message.is_self === true) return "我";
  const name = (message.sender_display_name ?? "").trim();
  if (name !== "") return name;
  const uid = (message.sender_uid ?? "").trim();
  return uid === "" ? "发送者未上传" : uid;
};

const encodeMarkdownPath = (path: string): string =>
  path
    .replaceAll("%", "%25")
    .replaceAll(" ", "%20")
    .replaceAll("(", "%28")
    .replaceAll(")", "%29")
    .replaceAll("[", "%5B")
    .replaceAll("]", "%5D")
    .replaceAll("#", "%23")
    .replaceAll("?", "%3F");

const quoteBlock = (text: string): string =>
  text
    .split(/\r?\n/u)
    .map((line) => (line === "" ? ">" : `> ${line}`))
    .join("\n");

const formatDuration = (durationMs: number | null | undefined): string | null => {
  if (durationMs === null || durationMs === undefined || durationMs <= 0) return null;
  const seconds = Math.max(1, Math.round(durationMs / 1000));
  return `${String(seconds)}″`;
};

const formatReplyBlock = (
  message: RenderMessage,
  messagesById?: ReadonlyMap<string, RenderMessage>,
): string | null => {
  if (message.reply_preview !== null) {
    const speaker = message.reply_preview.sender_display_name?.trim() || "原消息";
    const text = message.reply_preview.content_text.trim();
    const fallback =
      message.reply_preview.attachments.length > 0
        ? `[${KIND_LABELS[message.reply_preview.attachments[0]?.kind ?? "unknown"]}]`
        : "[非文本消息]";
    return quoteBlock(`引用 ${speaker}：${text === "" ? fallback : text}`);
  }
  if (message.reply_to_id !== null && messagesById !== undefined) {
    const resolved = replyPreviewFor(message.reply_to_id, messagesById);
    if (resolved !== null) {
      return quoteBlock(`引用 ${resolved.senderName}：${resolved.snippet}`);
    }
  }
  return null;
};

const formatMergedForwardBlock = (card: AppCard): string => {
  const baseText = mergedForwardCopyText(card);
  const topSet = new Set(card.items);
  const nestedExtras = mergedForwardFlatItems(card).filter((item) => !topSet.has(item));
  const lines = [baseText];
  if (nestedExtras.length > 0) {
    lines.push("嵌套记录展开：");
    for (const item of nestedExtras) {
      lines.push(`- ${mergedForwardItemSummary(item)}`);
    }
  }
  return quoteBlock(lines.join("\n"));
};

const formatCardBlock = (card: AppCard): string => {
  if (card.kind === "merged_forward") {
    return formatMergedForwardBlock(card);
  }
  const label = CARD_KIND_LABELS[card.kind];
  const title = card.title.trim();
  const parts: string[] = [title === "" ? `[${label}]` : `[${label}] ${title}`];
  const subtitle = card.subtitle?.trim() ?? "";
  if (subtitle !== "") parts.push(subtitle);
  if (card.transfer_amount) parts.push(`金额：${card.transfer_amount}`);
  if (card.url) parts.push(card.url);
  return quoteBlock(parts.join("\n"));
};

const formatAttachmentLine = (
  attachment: AttachmentSummary,
  attachmentPaths: ReadonlyMap<string, string>,
  missingIds: ReadonlySet<string>,
  excludedVideos: ReadonlySet<string>,
): string => {
  const path = attachmentPaths.get(attachment.id);
  const kindLabel = KIND_LABELS[attachment.kind];
  if (path !== undefined) {
    const linkTarget = encodeMarkdownPath(path);
    if (attachment.kind === "image") {
      const alt = attachment.file_name?.trim() || "图片";
      return `![${alt}](${linkTarget})`;
    }
    if (attachment.kind === "audio") {
      const dur = formatDuration(attachment.duration_ms);
      return `[语音${dur === null ? "" : ` ${dur}`}](${linkTarget})`;
    }
    if (attachment.kind === "video") {
      const dur = formatDuration(attachment.duration_ms);
      return `[视频${dur === null ? "" : ` ${dur}`}](${linkTarget})`;
    }
    const fileLabel = attachment.file_name?.trim() || "文件";
    return `[${fileLabel}](${linkTarget})`;
  }
  if (attachment.kind === "emoji") {
    return "[动画表情]";
  }
  if (excludedVideos.has(attachment.id)) {
    return "[视频（未包含在导出中）]";
  }
  if (missingIds.has(attachment.id) || !attachment.content_available) {
    return `[${kindLabel}（未能获取）]`;
  }
  return `[${kindLabel}]`;
};

const formatMessageTimeRange = (messages: readonly RenderMessage[]): string => {
  const first = messages[0];
  const last = messages.at(-1);
  if (first === undefined || last === undefined) return "无消息";
  const start = formatDateTimeSeparator(Math.min(first.created_at, last.created_at));
  const end = formatDateTimeSeparator(Math.max(first.created_at, last.created_at));
  return start === end ? start : `${start} ~ ${end}`;
};

export interface BuildMarkdownOptions {
  title: string;
  messages: readonly RenderMessage[];
  attachmentPaths?: ReadonlyMap<string, string>;
  missingIds?: ReadonlySet<string>;
  excludedVideos?: ReadonlySet<string>;
  messagesById?: ReadonlyMap<string, RenderMessage>;
  generatedAt?: Date;
}

export const buildMarkdownDocument = (options: BuildMarkdownOptions): string => {
  const title = options.title.trim() === "" ? "聊天记录" : options.title.trim();
  const attachmentPaths = options.attachmentPaths ?? new Map<string, string>();
  const missingIds = options.missingIds ?? new Set<string>();
  const excludedVideos = options.excludedVideos ?? new Set<string>();
  const stamp = formatDateTimeSeparator(
    Math.floor((options.generatedAt ?? new Date()).getTime() / 1000),
  );

  const sections: string[] = [
    [
      `# ${title}`,
      "",
      `- 时间范围：${formatMessageTimeRange(options.messages)}`,
      `- 消息数：${String(options.messages.length)}`,
      `- 导出时间：${stamp}`,
    ].join("\n"),
  ];

  for (const message of options.messages) {
    const lines: string[] = [
      `### ${formatDateTimeSeparator(message.created_at)} · ${senderLabel(message)}`,
    ];

    const replyBlock = formatReplyBlock(message, options.messagesById);
    if (replyBlock !== null) {
      lines.push("", replyBlock);
    }

    const text = message.content_text.trim();
    if (message.app_card !== null) {
      if (text !== "" && message.app_card.kind !== "merged_forward") {
        lines.push("", text);
      }
      lines.push("", formatCardBlock(message.app_card));
    } else if (text !== "") {
      lines.push("", text);
    }

    if (message.transcript !== null) {
      if (message.transcript.status === "ok" && message.transcript.text.trim() !== "") {
        const suffix = message.transcript.low_confidence ? "（可能不准确）" : "";
        lines.push("", `[语音转写${suffix}] ${message.transcript.text.trim()}`);
      } else if (message.transcript.status === "empty") {
        lines.push("", "[语音转写]（未识别到有效内容）");
      }
    }

    if (message.attachments.length > 0) {
      lines.push("");
      for (const attachment of message.attachments) {
        lines.push(
          formatAttachmentLine(attachment, attachmentPaths, missingIds, excludedVideos),
        );
      }
    }

    if (lines.length === 1) {
      lines.push("", "[非文本消息]");
    }

    sections.push(lines.join("\n"));
  }

  return `${sections.join("\n\n")}\n`;
};

export interface MarkdownExportOptions {
  conversationName: string;
  messages: readonly RenderMessage[];
  messagesById?: ReadonlyMap<string, RenderMessage>;
  loaders: BundleLoaders;
  includeVideos: boolean;
  useOriginals: boolean;
  voiceExtension: "mp3" | "wav";
  onProgress?: (text: string) => void;
  generatedAt?: Date;
}

export interface MarkdownExportResult {
  fileName: string;
  format: "md" | "zip";
  missingSummary: string | null;
  plan: BundlePlan;
}

const combineMissing = (
  plan: BundlePlan,
  fetchedMissing: Record<BundleKind, number>,
): Record<BundleKind, number> => ({
  image: plan.unavailable.image + fetchedMissing.image,
  audio: plan.unavailable.audio + fetchedMissing.audio,
  video: plan.unavailable.video + fetchedMissing.video,
  file: plan.unavailable.file + fetchedMissing.file,
});

export const exportMarkdownArchive = async (
  options: MarkdownExportOptions,
): Promise<MarkdownExportResult> => {
  const generatedAt = options.generatedAt ?? new Date();
  const plan = planBundle(options.messages, {
    includeVideos: options.includeVideos,
    useOriginals: options.useOriginals,
    voiceExtension: options.voiceExtension,
  });

  const fetched = await fetchBundle(plan, options.loaders, {
    useOriginals: options.useOriginals,
    ...(options.onProgress === undefined
      ? {}
      : {
          onProgress: (done, total) => {
            options.onProgress?.(`正在取附件 ${String(done)}/${String(total)}…`);
          },
        }),
  });

  const attachmentPaths = new Map(
    fetched.fetched.map((item) => [item.entry.attachmentId, item.path]),
  );
  const mdText = buildMarkdownDocument({
    title: options.conversationName,
    messages: options.messages,
    attachmentPaths,
    missingIds: fetched.missingIds,
    excludedVideos: new Set(plan.excludedVideos),
    ...(options.messagesById === undefined ? {} : { messagesById: options.messagesById }),
    generatedAt,
  });

  const lacking = combineMissing(plan, fetched.missing);
  const missingSummary = describeMissing(lacking);
  const baseName = exportFileBaseName(options.conversationName, generatedAt);

  if (fetched.fetched.length === 0) {
    const fileName = `${baseName}.md`;
    downloadBlob(
      new Blob([mdText], { type: "text/markdown;charset=utf-8" }),
      fileName,
    );
    return { fileName, format: "md", missingSummary, plan };
  }

  options.onProgress?.("正在打包…");
  const { default: JSZip } = await import("jszip");
  const zip = new JSZip();
  zip.file(MARKDOWN_DOC_NAME, mdText, { compression: "DEFLATE" });
  for (const item of fetched.fetched) {
    zip.file(item.path, item.blob, { compression: "STORE" });
  }
  if (missingSummary !== null) {
    zip.file(
      MARKDOWN_MISSING_NAME,
      `以下媒体未能包含在本次导出中：${missingSummary}\n`,
      { compression: "DEFLATE" },
    );
  }
  const blob = await zip.generateAsync({ type: "blob" });
  const fileName = `${baseName}.zip`;
  downloadBlob(blob, fileName);
  return { fileName, format: "zip", missingSummary, plan };
};
