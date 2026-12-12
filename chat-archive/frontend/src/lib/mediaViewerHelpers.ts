import type { AttachmentSummary } from "@/api/archiveApi";
import { formatFileSize } from "@/lib/fileKinds";
import { formatDateTimeSeparator } from "@/utils/time";

export type CanvasMode = "theme" | "darkroom" | "checker";
export type RotationDeg = 0 | 90 | 180 | 270;

export interface MediaMetadataItem {
  attachment: AttachmentSummary;
  senderName: string;
  createdAt: number;
}

export interface ImageDimensions {
  width: number;
  height: number;
}

export function isImageMediaKind(kind: AttachmentSummary["kind"] | undefined): boolean {
  return kind === "image" || kind === "emoji";
}

export async function measureImageBlobDimensions(blob: Blob): Promise<ImageDimensions | null> {
  if (typeof createImageBitmap !== "function") return null;
  try {
    const bitmap = await createImageBitmap(blob);
    const dims = bitmap.width > 0 && bitmap.height > 0 ? { width: bitmap.width, height: bitmap.height } : null;
    bitmap.close();
    return dims;
  } catch {
    return null;
  }
}

export function mediaDisplayTitle(item: MediaMetadataItem | null): string {
  if (item === null) return "媒体";
  const rawName = item.attachment.file_name?.trim() ?? "";
  if (rawName !== "") return rawName;
  if (item.attachment.kind === "video") return "视频";
  if (item.attachment.kind === "emoji") return "表情";
  if (item.attachment.kind === "image") return "图片";
  return "媒体";
}

export function mediaSubtitle(
  item: MediaMetadataItem | null,
  activeIndex: number,
  total: number,
  dimensions: ImageDimensions | undefined,
): string {
  if (item === null) return "";
  const parts: string[] = [];
  if (item.senderName.trim() !== "") parts.push(item.senderName);
  // 真实微信时间戳都在 2001 年之后；单测里常见的占位时间戳（如 1、2）不拼 1970 年。
  if (item.createdAt >= 1_000_000_000) {
    parts.push(formatDateTimeSeparator(item.createdAt));
  }
  if (dimensions !== undefined) {
    parts.push(`${String(dimensions.width)} × ${String(dimensions.height)}`);
  } else {
    const sizeText = formatFileSize(item.attachment.size);
    if (sizeText !== null) parts.push(sizeText);
  }
  parts.push(`${String(activeIndex + 1)} / ${String(total)}`);
  return parts.join(" · ");
}

function getClipboardWriter(): ((items: ClipboardItems) => Promise<void>) | null {
  if (typeof navigator === "undefined" || typeof ClipboardItem === "undefined") return null;
  const clipboard: unknown = Reflect.get(navigator, "clipboard");
  if (typeof clipboard !== "object" || clipboard === null) return null;
  const write: unknown = Reflect.get(clipboard, "write");
  if (typeof write !== "function") return null;
  return (items: ClipboardItems) =>
    (write as (this: unknown, data: ClipboardItems) => Promise<void>).call(clipboard, items);
}

export function canWriteImageToClipboard(): boolean {
  return getClipboardWriter() !== null;
}

async function toPngBlob(blob: Blob, imageEl: HTMLImageElement | null): Promise<Blob> {
  if (blob.type === "image/png") return blob;
  if (
    imageEl !== null &&
    imageEl.naturalWidth > 0 &&
    imageEl.naturalHeight > 0 &&
    typeof document !== "undefined"
  ) {
    const canvas = document.createElement("canvas");
    canvas.width = imageEl.naturalWidth;
    canvas.height = imageEl.naturalHeight;
    const context = canvas.getContext("2d");
    if (context !== null && typeof canvas.toBlob === "function") {
      context.drawImage(imageEl, 0, 0);
      const rendered = await new Promise<Blob | null>((resolve) => {
        canvas.toBlob((out) => {
          resolve(out);
        }, "image/png");
      });
      if (rendered !== null) return rendered;
    }
  }
  return new Blob([blob], { type: "image/png" });
}

export async function copyImageBlobToClipboard(
  blob: Blob,
  imageEl: HTMLImageElement | null,
): Promise<boolean> {
  const write = getClipboardWriter();
  if (write === null) return false;
  try {
    const pngBlob = await toPngBlob(blob, imageEl);
    await write([new ClipboardItem({ "image/png": pngBlob })]);
    return true;
  } catch {
    return false;
  }
}

export function computeRotateFitScale(
  rotation: RotationDeg,
  stage: HTMLElement | null,
  element: HTMLImageElement | null,
): number {
  if (rotation !== 90 && rotation !== 270) return 1;
  if (
    stage === null ||
    element === null ||
    element.naturalWidth === 0 ||
    element.naturalHeight === 0
  ) {
    return 1;
  }
  const style = typeof getComputedStyle === "function" ? getComputedStyle(stage) : null;
  const padX = style !== null ? parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) : 0;
  const padY = style !== null ? parseFloat(style.paddingTop) + parseFloat(style.paddingBottom) : 0;
  const availW = Math.max(1, stage.clientWidth - padX);
  const availH = Math.max(1, stage.clientHeight - padY);
  const baseRatio = Math.min(
    element.clientWidth / element.naturalWidth,
    element.clientHeight / element.naturalHeight,
  );
  const renderedW = element.naturalWidth * baseRatio;
  const renderedH = element.naturalHeight * baseRatio;
  if (renderedW <= 0 || renderedH <= 0) return 1;
  return Math.min(1, availW / renderedH, availH / renderedW);
}
