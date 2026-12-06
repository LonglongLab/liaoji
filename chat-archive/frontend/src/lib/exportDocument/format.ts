/**
 * 导出成什么（PSU-2.169；PSU-2.306 新增 Markdown）。
 *
 * 住在模块里而不是组件里：`<script setup>` 不能 `export`，把类型写在那里，
 * 调用方 import 到的是 `any`，于是所有用到它的地方静默失去类型
 * （ESLint 的 `no-unsafe-assignment` 会把这一片全点亮，那是唯一的提示）。
 */
/**
 * `bundle` = 网页（压缩包）：网页 + `附件/` 目录（PSU-2.179）。
 * `markdown` = Markdown（适配 AI / Obsidian）：纯文字直接 `.md`，含媒体打包 `聊天记录.md + 附件/` ZIP（PSU-2.306）。
 * `image` = 图片（长图）。
 */
export type ExportFormat = "bundle" | "markdown" | "image";

export interface ExportFormatOption {
  readonly id: ExportFormat;
  readonly name: string;
  readonly hint: string;
}

export const EXPORT_FORMAT_OPTIONS: readonly ExportFormatOption[] = [
  {
    id: "bundle",
    name: "网页（压缩包）",
    hint: "解压后双击网页就能看。图片能放大，语音、视频能播，文件能打开，断网也行",
  },
  {
    id: "markdown",
    name: "Markdown（适配 AI / Obsidian）",
    hint: "适合发给 AI 或存进 Obsidian",
  },
  {
    id: "image",
    name: "图片（长图）",
    hint: "发给人看；太长的话会按消息之间的空隙切成多张，打包成一个 zip。嵌套的聊天记录就地展开，语音、视频只留样子",
  },
];
