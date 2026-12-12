import type {
  AgentAccessGrant,
  AgentChatScope,
  AgentSelectionHandoff,
} from "@/api/archiveApi";
import type { RenderMessage } from "@/lib/transcript";
import { formatTimeOfDay, isSameLocalDay } from "@/utils/time";

export const MAX_AI_SELECTION_MESSAGES = 500;
export const MAX_GRANT_SELECTED_CHATS = 500;
export const AI_MCP_GUIDE_STORAGE_KEY = "liaoji.ai-handoff.mcp-guide-ack.v1";

export const hasSeenAiMcpGuide = (): boolean => {
  try {
    return globalThis.localStorage.getItem(AI_MCP_GUIDE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
};

export const markAiMcpGuideSeen = (): void => {
  try {
    globalThis.localStorage.setItem(AI_MCP_GUIDE_STORAGE_KEY, "1");
  } catch {
    // 隐私模式或存储受限时静默降级，不阻断复制。
  }
};

export type GrantActionPlan =
  | { readonly kind: "create" }
  | {
      readonly kind: "update";
      readonly grant: AgentAccessGrant;
      readonly scope: AgentChatScope;
    }
  | {
      readonly kind: "blocked";
      readonly reason: "sync_state" | "limit_reached";
    };

export const sanitizeHandoffDisplayName = (displayName: string): string => {
  const collapsed = displayName
    .replace(/[\r\n\u2028\u2029]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return collapsed === "" ? "聊天" : collapsed;
};

const pad2 = (value: number): string => String(value).padStart(2, "0");

const formatIsoDay = (unixSeconds: number): string => {
  const date = new Date(unixSeconds * 1000);
  return `${String(date.getFullYear())}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
};

export const formatHandoffTimeRange = (
  startAt: number | null | undefined,
  endAt: number | null | undefined,
  messages?: readonly RenderMessage[],
): string => {
  const fallbackStart = messages?.[0]?.created_at ?? null;
  const fallbackEnd = messages?.at(-1)?.created_at ?? null;
  const start = startAt ?? fallbackStart;
  const end = endAt ?? fallbackEnd;
  if (start === null && end === null) return "时间未知";
  const left = start ?? end ?? 0;
  const right = end ?? start ?? 0;
  const lo = Math.min(left, right);
  const hi = Math.max(left, right);
  const loTime = formatTimeOfDay(lo);
  const hiTime = formatTimeOfDay(hi);
  if (isSameLocalDay(lo, hi)) {
    return loTime === hiTime
      ? `${formatIsoDay(lo)} ${loTime}`
      : `${formatIsoDay(lo)} ${loTime}–${hiTime}`;
  }
  return `${formatIsoDay(lo)} ${loTime}–${formatIsoDay(hi)} ${hiTime}`;
};

export const formatAgentSelectionPrompt = (input: {
  handoff: AgentSelectionHandoff;
  displayName: string;
  messages?: readonly RenderMessage[];
}): string => {
  const safeDisplayName = sanitizeHandoffDisplayName(input.displayName);
  const timeRangeText = formatHandoffTimeRange(
    input.handoff.start_at,
    input.handoff.end_at,
    input.messages,
  );
  const mediaPart =
    input.handoff.media_count > 0
      ? `，含 ${String(input.handoff.media_count)} 个媒体附件`
      : "";
  const line1 = `我从聊册中选了 ${String(input.handoff.message_count)} 条消息（${safeDisplayName}，${timeRangeText}${mediaPart}），selection_id: ${input.handoff.selection_id}`;
  const line2 = "请调用 liaoji_get_selection 读取后，按我的要求处理：";
  return `${line1}\n${line2}`;
};

export const isConversationAuthorized = (
  grants: readonly AgentAccessGrant[],
  accountId: string,
  conversationId: string,
): boolean =>
  grants.some(
    (grant) =>
      grant.account_id === accountId &&
      grant.scope !== null &&
      (grant.scope.mode === "all" ||
        grant.scope.conversation_ids.includes(conversationId)),
  );

const isEditableSelectedGrant = (grant: AgentAccessGrant): boolean =>
  grant.scope !== null &&
  grant.scope.mode === "selected" &&
  grant.sync_state !== "conflict" &&
  grant.sync_state !== "paused" &&
  grant.sync_state !== "pending";

export const planGrantForConversation = (
  grants: readonly AgentAccessGrant[],
  accountId: string,
  conversationId: string,
): GrantActionPlan => {
  const active = grants.filter(
    (grant) => grant.account_id === accountId && grant.scope !== null,
  );
  if (active.length === 0) {
    return { kind: "create" };
  }
  const editable = active.find(
    (grant) =>
      isEditableSelectedGrant(grant) &&
      (grant.scope?.conversation_ids.length ?? 0) < MAX_GRANT_SELECTED_CHATS,
  );
  if (editable !== undefined && editable.scope !== null) {
    const ids = editable.scope.conversation_ids.includes(conversationId)
      ? [...editable.scope.conversation_ids]
      : [...editable.scope.conversation_ids, conversationId];
    return {
      kind: "update",
      grant: editable,
      scope: {
        mode: "selected",
        conversation_ids: ids,
        ...(editable.scope.allow_favorites === true ? { allow_favorites: true } : {}),
      },
    };
  }
  const atLimit = active.some(
    (grant) =>
      isEditableSelectedGrant(grant) &&
      (grant.scope?.conversation_ids.length ?? 0) >= MAX_GRANT_SELECTED_CHATS,
  );
  return {
    kind: "blocked",
    reason: atLimit ? "limit_reached" : "sync_state",
  };
};
