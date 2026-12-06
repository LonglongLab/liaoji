import { defineStore } from "pinia";
import type { ExportScope } from "@/api/archiveApi";
import { dateInputToUnixEnd, dateInputToUnixStart } from "@/utils/time";

const emptyNames = (): Record<string, string> => ({});

export type ExportPeriod = "all" | "today" | "month" | "week" | "thismonth" | "custom";
const defaultPeriod = (): ExportPeriod => "month";
interface ExportDates { from: string; to: string }
const MAX_EXPORT_TITLE_LENGTH = 80;
const ILLEGAL_FILENAME_CHARS = /[\\/:*?"<>|]/g;
const CONTROL_CHARS = /[\p{Cc}]+/gu;

const localDateInput = (date: Date): string =>
  `${String(date.getFullYear())}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
const presetExportDates = (period: Exclude<ExportPeriod, "custom">): ExportDates => {
  if (period === "all") return { from: "", to: "" };
  const now = new Date();
  const start = new Date(now);
  if (period === "thismonth") start.setDate(1);
  else if (period !== "today") start.setDate(start.getDate() - (period === "month" ? 29 : 6));
  return { from: localDateInput(start), to: localDateInput(now) };
};
export const exportDateLabel = (from: string, to: string): string =>
  from === to ? from || "全部时间" : `${from} 至 ${to}`;

export const sanitizeExportTitle = (raw: string): string =>
  raw
    .replace(CONTROL_CHARS, " ")
    .replace(ILLEGAL_FILENAME_CHARS, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+|\.+$/g, "")
    .trim()
    .slice(0, MAX_EXPORT_TITLE_LENGTH)
    .trim();

const compactDateSegment = (from: string, to: string): string => {
  if (!from && !to) return "全部时间";
  if (from === to) return from;
  return `${from}至${to}`;
};

const fitText = (value: string, maxLen: number): string => {
  if (maxLen <= 0) return "";
  if (value.length <= maxLen) return value;
  return value.slice(0, maxLen).trim();
};

interface DefaultExportTitleOptions {
  allConversations: boolean;
  conversationIds: readonly string[];
  conversationNames: Readonly<Record<string, string>>;
  period: ExportPeriod;
  dateFromInput: string;
  dateToInput: string;
  activeOverrides: ReadonlyArray<readonly [string, ExportDates]>;
}

const resolveTitleTimeSegment = (options: DefaultExportTitleOptions): string => {
  if (!options.allConversations && options.conversationIds.length === 1) {
    const onlyOverride = options.activeOverrides.find(([id]) => id === options.conversationIds[0]);
    if (onlyOverride !== undefined) return compactDateSegment(onlyOverride[1].from, onlyOverride[1].to);
  } else if (options.activeOverrides.length > 0) {
    return "自选时间";
  }
  if (options.period === "all") return "全部时间";
  if (options.dateFromInput && options.dateToInput) {
    return compactDateSegment(options.dateFromInput, options.dateToInput);
  }
  return "";
};

const resolveTitleWhoSegment = (options: DefaultExportTitleOptions, budget: number): string => {
  if (options.allConversations) return "全部聊天";
  const names = options.conversationIds
    .map((id) => sanitizeExportTitle(options.conversationNames[id] ?? ""))
    .filter((name) => name !== "");
  const total = options.conversationIds.length;
  if (total === 1) return fitText(names[0] ?? "聊天记录", budget);
  if (names.length === 2 && total === 2) return fitText(`${names[0] ?? ""}、${names[1] ?? ""}`, budget);
  if (names.length > 0 && total >= 2) {
    const tail = `等${String(total)}个聊天`;
    const fittedLead = fitText(names.slice(0, 2).join("、"), Math.max(4, budget - tail.length));
    return fittedLead ? `${fittedLead}${tail}` : `${String(total)}个聊天`;
  }
  return total > 1 ? `${String(total)}个聊天` : "聊天记录";
};

export const buildDefaultExportTitle = (options: DefaultExportTitleOptions): string => {
  const when = resolveTitleTimeSegment(options);
  const suffix = when ? ` · ${when}` : "";
  const whoBudget = Math.max(12, MAX_EXPORT_TITLE_LENGTH - suffix.length);
  const who = resolveTitleWhoSegment(options, whoBudget);
  return sanitizeExportTitle(`${who}${suffix}`) || "聊天记录";
};

const emptyRanges = (): Record<string, ExportDates> => ({});
const validDates = (from: string, to: string): boolean =>
  from <= to && dateInputToUnixStart(from) !== null && dateInputToUnixEnd(to) !== null;

export const useExportBuilderStore = defineStore("exportBuilder", {
  state: () => {
    const dates = presetExportDates("month");
    return {
      workspaceIdentity: null as string | null,
      conversationIds: [] as string[],
      allConversations: false,
      conversationNames: emptyNames(),
      customTitle: null as string | null,
      dateFromInput: dates.from,
      dateToInput: dates.to,
      dateOverrides: emptyRanges(),
      period: defaultPeriod(),
      includeImages: true,
      includeAudio: true,
      includeFiles: true,
      includeVideo: false,
      step: 1,
      followingJobId: null as string | null,
      followingExportId: null as string | null,
    };
  },
  getters: {
    hasScope: (state) => state.allConversations || state.conversationIds.length > 0,
    activeOverrides: (state) => Object.entries(state.dateOverrides)
      .filter(([id]) => state.allConversations || state.conversationIds.includes(id)),
    validDates(): boolean {
      return (this.period === "all" || validDates(this.dateFromInput, this.dateToInput))
        && this.activeOverrides.every(([, range]) => (range.from === "" && range.to === "") || validDates(range.from, range.to));
    },
    defaultTitle(): string {
      return buildDefaultExportTitle({
        allConversations: this.allConversations,
        conversationIds: this.conversationIds,
        conversationNames: this.conversationNames,
        period: this.period,
        dateFromInput: this.dateFromInput,
        dateToInput: this.dateToInput,
        activeOverrides: this.activeOverrides,
      });
    },
    resolvedTitle(): string {
      const custom = this.customTitle === null ? "" : sanitizeExportTitle(this.customTitle);
      return custom || this.defaultTitle || "聊天记录";
    },
  },
  actions: {
    bindWorkspace(identity: string): void {
      if ((this.workspaceIdentity !== null && this.workspaceIdentity !== identity)
          || (this.workspaceIdentity === null && identity.startsWith("remote:"))) this.$reset();
      this.workspaceIdentity = identity;
    },
    presetConversation(id: string): void {
      this.conversationIds = [id];
      this.allConversations = false;
      this.customTitle = null;
      this.dateOverrides = {};
      this.setPeriod("month");
      this.step = 1;
    },
    setPeriod(period: Exclude<ExportPeriod, "custom">): void {
      const { from, to } = presetExportDates(period);
      this.period = period;
      this.dateFromInput = from;
      this.dateToInput = to;
    },
    toggleConversation(id: string): void {
      this.allConversations = false;
      this.conversationIds = this.conversationIds.includes(id)
        ? this.conversationIds.filter((value) => value !== id) : [...this.conversationIds, id];
      if (!this.conversationIds.includes(id)) Reflect.deleteProperty(this.dateOverrides, id);
    },
    scopeFor(accountId: string): ExportScope {
      if (!this.hasScope || !this.validDates) throw new Error("请选择聊天和有效日期");
      const kinds: NonNullable<ExportScope["attachment_kinds"]> = [];
      if (this.includeImages) kinds.push("image", "emoji");
      if (this.includeAudio) kinds.push("audio");
      if (this.includeFiles) kinds.push("file");
      if (this.includeVideo) kinds.push("video");
      return {
        account_id: accountId,
        conversation_ids: this.allConversations ? [] : [...this.conversationIds],
        message_types: [],
        attachment_kinds: kinds,
        title: this.resolvedTitle,
        ...(this.activeOverrides.length ? {
          conversation_date_ranges: this.activeOverrides.map(([id, range]) => ({
            conversation_id: id,
            date_from: dateInputToUnixStart(range.from),
            date_to: dateInputToUnixEnd(range.to),
          })),
        } : {}),
        ...(this.period !== "all" ? {
          date_from: dateInputToUnixStart(this.dateFromInput),
          date_to: dateInputToUnixEnd(this.dateToInput),
        } : {}),
      };
    },
    startFollowing(jobId: string, exportId: string): void {
      this.followingJobId = jobId;
      this.followingExportId = exportId;
    },
    clearFollowing(): void { this.followingJobId = null; this.followingExportId = null; },
    resetForAccount(): void { this.$reset(); },
  },
});
