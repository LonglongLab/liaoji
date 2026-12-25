import createClient from "openapi-fetch";
import { recordLastApiError } from "@/lib/lastApiError";
import { noteSearchHeaders, observeSearchRequest } from "@/lib/searchTiming";
import { isMediaCancellation, type MediaRequestOptions } from "@/lib/mediaRequests";

import type { components, operations, paths } from "./schema";

export type Bootstrap = components["schemas"]["Bootstrap"];
export type AccountSummary = components["schemas"]["AccountSummary"];
export type DeploymentCapabilities = components["schemas"]["DeploymentCapabilities"];
export type Deployment = DeploymentCapabilities["deployment"];
export type AuthState = DeploymentCapabilities["auth_state"];
export type Capability = components["schemas"]["Capability"];
export type CapabilityId = components["schemas"]["CapabilityId"];
export type RemoteShare = components["schemas"]["RemoteShare"];
export type AppCard = components["schemas"]["AppCard"];
export type AppCardItem = components["schemas"]["AppCardItem"];
export type PublicShare = components["schemas"]["PublicShare"];
export type ShareDraftRequest = components["schemas"]["ShareDraftRequest"];
export type ShareSnapshot = components["schemas"]["ShareSnapshot"];
export type ShareSnapshotMessage = components["schemas"]["ShareSnapshotMessage"];
export type ShareSnapshotAttachment = components["schemas"]["ShareSnapshotAttachment"];
export type CapabilityState = Capability["state"];
export type SourceProbe = components["schemas"]["SourceProbe"];
export type KeyAcquisitionStatus = components["schemas"]["KeyAcquisitionStatus"];
export type KeyAcquisitionStage = KeyAcquisitionStatus["stage"];
export type SourcePage = components["schemas"]["SourcePage"];
export type SourceSummary = components["schemas"]["SourceSummary"];
export type StoredSourceKeySummary = components["schemas"]["StoredSourceKeySummary"];
export type SourceKeyKind = "message" | "image";
export type SourceConversationPage = components["schemas"]["SourceConversationPage"];
export type SourceConversation = SourceConversationPage["items"][number];
export type Job = components["schemas"]["Job"];
export type JobEventPayload = components["schemas"]["JobEventPayload"];
export type PublicError = components["schemas"]["Error"]["error"];
export type ConversationSummary = components["schemas"]["ConversationSummary"];
export type MatchedMemberTag = components["schemas"]["MatchedMemberTag"];
export type ConversationDetail = components["schemas"]["ConversationDetail"];
export type ConversationExclusionResult = components["schemas"]["ConversationExclusionResult"];
export type ConversationPage = components["schemas"]["ConversationPage"];
export type AgentChatScope = Omit<components["schemas"]["AgentChatScope"], "allow_favorites"> & {
  allow_favorites?: boolean;
};
export type AgentAccessGrant = Omit<components["schemas"]["AgentAccessGrant"], "scope"> & {
  scope: AgentChatScope | null;
};
export type AgentAccessStatus = Omit<components["schemas"]["AgentAccessStatus"], "grants"> & {
  grants: AgentAccessGrant[];
};
export type CreateAgentSelectionHandoffRequest = components["schemas"]["CreateAgentSelectionHandoffRequest"];
export type AgentSelectionHandoff = components["schemas"]["AgentSelectionHandoff"];
export type ConversationMember = components["schemas"]["ConversationMember"];
export type ConversationMemberPage = components["schemas"]["ConversationMemberPage"];
export type ContactSummary = components["schemas"]["ContactSummary"];
export type MessageSummary = components["schemas"]["MessageSummary"];
export type MessagePage = components["schemas"]["MessagePage"];
export type MessageWindow = components["schemas"]["MessageWindow"];
export type AttachmentSummary = components["schemas"]["AttachmentSummary"];
export type RemoteArchiveStatus = components["schemas"]["RemoteArchiveStatus"];
export type IssuedPairingCode = components["schemas"]["IssuedPairingCode"];
export type PairedDevice = components["schemas"]["PairedDevice"];
export type RemoteAccountsPage = components["schemas"]["RemoteAccountsPage"];
export type RemoteAccountSummary = components["schemas"]["RemoteAccountSummary"];
export type RemoteConversationSummary = components["schemas"]["RemoteConversationSummary"];
export type RemoteConversationPage = components["schemas"]["RemoteConversationPage"];
export type RemoteConversationMember = components["schemas"]["RemoteConversationMember"];
export type RemoteConversationMembersPage =
  components["schemas"]["RemoteConversationMembersPage"];
export type RemoteMessage = components["schemas"]["RemoteMessage"];
export type RemoteMessagePage = components["schemas"]["RemoteMessagePage"];
export type RemoteMessageWindow = components["schemas"]["RemoteMessageWindow"];
export type RemoteSearchPage = components["schemas"]["RemoteSearchPage"];
export type SemanticProviderMode = components["schemas"]["SemanticProviderMode"];
export type SemanticConfig = components["schemas"]["SemanticConfig"];
export type SemanticConfigUpdate = components["schemas"]["SemanticConfigUpdate"];
export type SemanticConfigVerification = components["schemas"]["SemanticConfigVerification"];
export type SemanticStatus = components["schemas"]["SemanticStatus"];
export type LocalSemanticProviderMode = components["schemas"]["LocalSemanticProviderMode"];
export type LocalSemanticConfig = components["schemas"]["LocalSemanticConfig"];
export type LocalSemanticConfigUpdate = components["schemas"]["LocalSemanticConfigUpdate"];
export type LocalSemanticStatus = components["schemas"]["LocalSemanticStatus"];
export type SemanticRebuildRequest = components["schemas"]["SemanticRebuildRequest"];
export type SemanticMatchedSubstring = components["schemas"]["SemanticMatchedSubstring"];
export type SemanticPreviewMessage = components["schemas"]["SemanticPreviewMessage"];
export type SemanticAnchorMessageRange = components["schemas"]["SemanticAnchorMessageRange"];
export type SemanticSearchHit = components["schemas"]["SemanticSearchHit"];
export type SemanticSearchPage = components["schemas"]["SemanticSearchPage"];
export type SemanticRuntimeStatus = SemanticSearchPage["semantic_status"];
export type RemoteAttachmentUrl = components["schemas"]["RemoteAttachmentUrl"];
export type RemoteThumbnailUrl = components["schemas"]["RemoteThumbnailUrl"];
export type ObjectStorageConfig = components["schemas"]["ObjectStorageConfig"];
export type ObjectStorageGeneration = components["schemas"]["ObjectStorageGeneration"];
export type ObjectStorageConfigUpdate = components["schemas"]["ObjectStorageConfigUpdate"];
export type BrowserBackupPolicy = components["schemas"]["BrowserBackupPolicy"];
export type BrowserManagementConfirmation = components["schemas"]["BrowserManagementConfirmation"];
export type SharedBackupRequest = components["schemas"]["SharedBackupRequest"];
export type ObjectStorageVerification = components["schemas"]["ObjectStorageVerification"];
export type BackupConfig = components["schemas"]["BackupConfig"];
export type BackupConfigUpdate = components["schemas"]["BackupConfigUpdate"];
export type BackupVerification = components["schemas"]["BackupVerification"];
export type BackupRun = components["schemas"]["BackupRun"];
export type BackupRunList = components["schemas"]["BackupRunList"];
export type BackupDownload = components["schemas"]["BackupDownload"];
export type BrowserSession = components["schemas"]["BrowserSession"];
export type BrowserSessionSummary = components["schemas"]["BrowserSessionSummary"];
export type BrowserClientInfo = components["schemas"]["BrowserClientInfo"];
export type BrowserSessionPage = components["schemas"]["BrowserSessionPage"];
export type TotpEnrollment = components["schemas"]["TotpEnrollment"];
export type TotpEnabled = components["schemas"]["TotpEnabled"];
export type ReauthState = components["schemas"]["ReauthState"];
export type ReauthPurpose = components["schemas"]["ReauthChallengeRequest"]["purpose"];
export type WebAuthnChallenge = components["schemas"]["WebAuthnChallenge"];
export type PasskeySummary = components["schemas"]["PasskeySummary"];
export type PasskeyPage = components["schemas"]["PasskeyPage"];
/** 浏览器 `PublicKeyCredential.toJSON()` 的形态；由 `lib/webauthn` 产出。 */
export type WebAuthnCredentialJson = Record<string, unknown>;
export type RemoteDeviceSummary = components["schemas"]["RemoteDeviceSummary"];
export type RemoteDevicePage = components["schemas"]["RemoteDevicePage"];
export type RemoteVersionCompatibility = components["schemas"]["RemoteVersionCompatibility"];
export type ServerHostUpdaterStatus = components["schemas"]["ServerHostUpdaterStatus"];
export type ServerUpdateStatus = components["schemas"]["ServerUpdateStatus"];
export type ServerUpdatePreferencesRequest = components["schemas"]["ServerUpdatePreferencesRequest"];
export type ServerUpdateApplyRequest = components["schemas"]["ServerUpdateApplyRequest"];
export type ServerUpdateRollbackRequest = components["schemas"]["ServerUpdateRollbackRequest"];
export type FeedbackSubmission = components["schemas"]["FeedbackSubmission"];
export type FeedbackAttachment = components["schemas"]["FeedbackAttachment"];
export type FeedbackReceipt = components["schemas"]["FeedbackReceipt"];
export type DiagnosticScalar = components["schemas"]["DiagnosticScalar"];
export type DiagnosticBreadcrumb = components["schemas"]["DiagnosticBreadcrumb"];
export type FaultDiagnostic = components["schemas"]["FaultDiagnostic"];
export type DiagnosticCheck = components["schemas"]["DiagnosticCheck"];
export type LastFaultInfo = components["schemas"]["LastFaultInfo"];
export type DiagnosticsSummary = components["schemas"]["DiagnosticsSummary"];
export type DiagAssistantTier = components["schemas"]["DiagAssistantTier"];
export type DiagAssistantEngineMode = components["schemas"]["DiagAssistantEngineMode"];
export type DiagAssistantStatus = components["schemas"]["DiagAssistantStatus"];
export type DiagAssistantSettingsUpdate = components["schemas"]["DiagAssistantSettingsUpdate"];
export type DiagAssistantPreflightRequest = components["schemas"]["DiagAssistantPreflightRequest"];
export type DiagAssistantKbMatch = components["schemas"]["DiagAssistantKbMatch"];
export type DiagAssistantPreflightResponse = components["schemas"]["DiagAssistantPreflightResponse"];
export type DiagAssistantProbeTraceItem = components["schemas"]["DiagAssistantProbeTraceItem"];
export type DiagAssistantPendingApproval = components["schemas"]["DiagAssistantPendingApproval"];
export type DiagAssistantScriptResult = components["schemas"]["DiagAssistantScriptResult"];
export type DiagAssistantErrorInfo = components["schemas"]["DiagAssistantErrorInfo"];
export type DiagAssistantHandoffDraft = components["schemas"]["DiagAssistantHandoffDraft"];
export type DiagAssistantDiagnoseRequest = components["schemas"]["DiagAssistantDiagnoseRequest"];
export type DiagAssistantApproveScriptRequest = components["schemas"]["DiagAssistantApproveScriptRequest"];
export type DiagAssistantDiagnoseResponse = components["schemas"]["DiagAssistantDiagnoseResponse"];
export type DiagAssistantPluginCheckResponse = components["schemas"]["DiagAssistantPluginCheckResponse"];
export type FavoriteCategory = components["schemas"]["FavoriteCategory"];
export type FavoriteSourceState = components["schemas"]["FavoriteSourceState"];
export type FavoriteSourceJump = components["schemas"]["FavoriteSourceJump"];
export type FavoriteAttachment = components["schemas"]["FavoriteAttachment"];
export type FavoriteArticleSnapshot = components["schemas"]["FavoriteArticleSnapshot"];
export type FavoriteSummary = components["schemas"]["FavoriteSummary"];
export type FavoriteDetail = components["schemas"]["FavoriteDetail"];
export type FavoriteListResponse = components["schemas"]["FavoriteListResponse"];
export type FavoriteRefreshResponse = components["schemas"]["FavoriteRefreshResponse"];
export type FavoriteMarkdownExportRequest = components["schemas"]["FavoriteMarkdownExportRequest"];
export type FavoriteSemanticHit = components["schemas"]["FavoriteSemanticHit"];
export type FavoriteSemanticSearchPage = components["schemas"]["FavoriteSemanticSearchPage"];
export type FavoritePreloadGuideItem = components["schemas"]["FavoritePreloadGuideItem"];
export type FavoritePreloadGuideGroup = components["schemas"]["FavoritePreloadGuideGroup"];
export type FavoritePreloadSummary = components["schemas"]["FavoritePreloadSummary"];
export type FavoriteBackfillResponse = components["schemas"]["FavoriteBackfillResponse"];
export type FavoritePreloadSession = components["schemas"]["FavoritePreloadSession"];
export type FavoritePreloadStartRequest = components["schemas"]["FavoritePreloadStartRequest"];
export type FavoriteCacheState = "all" | "uncached";

export interface FavoriteListOptions {
  category?: FavoriteCategory | null;
  cacheState?: FavoriteCacheState | null;
  q?: string;
  tag?: string | null;
  cursor?: string;
  limit?: number;
  signal?: AbortSignal;
}

export interface RemoteFavoriteListOptions extends FavoriteListOptions {
  sourceAccountId?: string | null;
}

export interface FavoriteSemanticSearchOptions {
  category?: FavoriteCategory | null;
  limit?: number;
  signal?: AbortSignal;
}

export interface FavoriteMarkdownExportResult {
  blob: Blob;
  filename: string;
  mediaType: string;
}

export interface ConversationListOptions {
  q?: string;
  tag?: string | null;
  cursor?: string;
  limit?: number;
}

export interface MessageListOptions {
  cursor?: string;
  limit?: number;
  /**
   * 调用方发起的取消。快速切换会话时，上一条会话那次读取已经没人要了——
   * 没有这条线，取消只是把结果丢掉，字节照下，跨境链路上照等。
   */
  signal?: AbortSignal;
}

export interface RemoteListOptions {
  cursor?: string;
  limit?: number;
  /**
   * 只要这个账号（上传流）的行——记录模型 v3（PSU-2.35b）。
   * 缺省不过滤，行为与 v2 完全一致；只对协商到 v3 的远端使用，
   * 旧远端会答 QUERY_INVALID 而不是悄悄忽略。
   */
  sourceAccountId?: string;
  /**
   * 只保留匹配这段文字的会话——记录模型 v4（PSU-2.39）。匹配会话名称，以及
   * 名字还没送到时列表实际显示的那个不透明标识。与本机 `listConversations` 的
   * `q` 是同一个输入框的同一次输入，只是这一端匹配得更少（远程归档没有联系人
   * 备注与群成员名单）。只用于会话列表。
   */
  q?: string;
  /**
   * 按微信原生联系人标签精确筛选（记录模型 v20，PSU-2.325）。
   */
  tag?: string | null;
  /** 调用方发起的取消，与本机 `MessageListOptions.signal` 同义。 */
  signal?: AbortSignal;
}

export interface RemoteConversationOptions {
  /** 与列表同一个账号作用域；缺省不过滤。 */
  sourceAccountId?: string;
}

export interface RemoteSearchOptions {
  signal?: AbortSignal;
  limit?: number;
  sourceAccountId?: string;
  /**
   * 与本机 `SearchOptions` **逐个同名**（记录模型 v7，PSU-2.45）：同一个搜索
   * 表单、同一批查询参数，前端不为「这是哪一端」记第二套名字。
   *
   * 远端到不了 v7 时任何一个都会当场 QUERY_INVALID——**绝不悄悄不筛**。
   */
  conversationIds?: string[];
  senderIds?: string[];
  messageTypes?: MessageType[];
  hasAttachment?: boolean;
  dateFrom?: number;
  dateTo?: number;
  cursor?: string;
}

export interface RemoteSemanticSearchOptions {
  signal?: AbortSignal;
  limit?: number;
  sourceAccountId?: string;
  conversationIds?: string[];
  dateFrom?: number;
  dateTo?: number;
}

export interface MessageWindowOptions {
  signal?: AbortSignal;
  before?: number;
  after?: number;
}

export interface RemoteMessageWindowOptions extends MessageWindowOptions {
  /** 远端会话的主键是三元组，定位也要指名是哪条上传流。 */
  sourceAccountId?: string;
}

export type SearchHit = components["schemas"]["SearchHit"];
export type SearchPage = components["schemas"]["SearchPage"];
export type MessageType = components["schemas"]["MessageType"];
export type ImportRequest = components["schemas"]["ImportRequest"];
export type ImportOptions = Partial<Omit<ImportRequest, "account_id">>;
export type CacheCategory = components["schemas"]["CacheCategory"];
export type CacheUsage = components["schemas"]["CacheUsage"];
export type CacheStatus = components["schemas"]["CacheStatus"];
export type CacheCleanupResult = components["schemas"]["CacheCleanupResult"];
export type AppSettings = components["schemas"]["AppSettings"];
export type LocalRefreshStatus = components["schemas"]["LocalRefreshStatus"];
export type TranscriptionCredentials =
  components["schemas"]["TranscriptionCredentials"];
/** 自动同步的开关、间隔与当前这一轮（PSU-2.133）。本机独有。 */
export type AutoSyncStatus = components["schemas"]["AutoSyncStatus"];
export type AutoSyncState = AutoSyncStatus["state"];
export type AutoSyncCycle = components["schemas"]["AutoSyncCycle"];
export type AutoSyncLastCycle = components["schemas"]["AutoSyncLastCycle"];
/** 开机自动启动状态（PSU-2.285）。本机独有。 */
export type AutostartStatus = components["schemas"]["AutostartStatus"];
export type SystemOpenResult = components["schemas"]["SystemOpenResult"];
/** 应用内卸载预览与确认（PSU-2.285）。本机独有。 */
export type UninstallPreview = components["schemas"]["UninstallPreview"];
export type UninstallRequest = components["schemas"]["UninstallRequest"];
export type UninstallAccepted = components["schemas"]["UninstallAccepted"];
export type SearchIndexState = components["schemas"]["SearchIndexState"];
export type StorageReclaimPreview = components["schemas"]["StorageReclaimPreview"];
/**
 * 一份搜索结果能不能当真。四个取值各有各的用户动作，别合并：
 * `ready` 完整；`building` 正在建、这一份可能不全；`unavailable` 索引结构坏了，
 * 要人来修；`not_initialized` 这个归档从来没建过索引，点一下就能建。
 */
export type SearchIndexStatus = components["schemas"]["SearchPage"]["index_status"];
export type UpdateStatus = components["schemas"]["UpdateStatus"];
export type UpdateDownloadProgress = components["schemas"]["UpdateDownloadProgress"];
// 界面向后端「投递」一次检查的理由（PSU-2.222）。manual 以外都立即返回、不等网络。
export type UpdateCheckTrigger = NonNullable<components["schemas"]["UpdateCheckRequest"]["trigger"]>;
export type SyncHealth = components["schemas"]["SyncHealth"];
export type FailedAttachmentErrorGroup = components["schemas"]["FailedAttachmentErrorGroup"];
export type FailedAttachmentUploadItem = components["schemas"]["FailedAttachmentUploadItem"];
export type FailedAttachmentUploadSummary = components["schemas"]["FailedAttachmentUploadSummary"];
/** 在微信中清理（PSU-2.186 / PSU-2.324），仅本机。 */
export type WechatCleanupReadiness = components["schemas"]["WechatCleanupReadiness"];
export type WechatCleanupKeepMonths = WechatCleanupReadiness["keep_months"];
export type ManualSyncResult = components["schemas"]["ManualSyncResult"];
export type StorageArea = components["schemas"]["StorageArea"];
export type StorageOverview = components["schemas"]["StorageOverview"];
export type StorageUnloadResult = components["schemas"]["StorageUnloadResult"];
export type ExportScope = components["schemas"]["ExportScope"];
export type ExportEstimate = components["schemas"]["ExportEstimate"];
export type ExportCreated = components["schemas"]["ExportCreated"];
export type ExportReport = components["schemas"]["ExportReport"];
export type ExportSummary = components["schemas"]["Export"];
export type ExportDeletion = components["schemas"]["ExportDeletion"];
export type ExportFormat = ExportSummary["format"];

export type SearchSort = NonNullable<
  NonNullable<operations["searchMessages"]["parameters"]["query"]>["sort"]
>;
export type FileClass = NonNullable<
  NonNullable<operations["searchMessages"]["parameters"]["query"]>["file_class"]
>[number];
export type ContactDirectoryPage = components["schemas"]["ContactDirectoryPage"];
export type ContactDirectoryEntry = components["schemas"]["ContactDirectoryEntry"];

export interface SearchOptions {
  signal?: AbortSignal;
  /**
   * 一个维度可以给多个值（PSU-2.74）：**维度之间是 AND、维度之内是 OR**。
   * 会话与发送人各最多 20 个，超过后端当场 QUERY_INVALID——不悄悄截断。
   */
  conversationIds?: string[];
  senderIds?: string[];
  messageTypes?: MessageType[];
  hasAttachment?: boolean;
  dateFrom?: number;
  dateTo?: number;
  cursor?: string;
  limit?: number;
  sort?: SearchSort;
  /** 「文件」下的第二层；必须与 `messageTypes: ["file"]` 同时给，否则后端拒。 */
  fileClasses?: FileClass[];
}

/** 会话内查找：会话已经在路径里，而这一端点的发送人仍是单值。 */
export interface ConversationSearchOptions {
  signal?: AbortSignal;
  senderId?: string;
  messageTypes?: MessageType[];
  hasAttachment?: boolean;
  dateFrom?: number;
  dateTo?: number;
  cursor?: string;
  limit?: number;
}

export interface ContactDirectoryOptions {
  q?: string;
  cursor?: string;
  limit?: number;
}

export type DailyStat = components["schemas"]["DailyStat"];
export type AnalysisPage = components["schemas"]["AnalysisPage"];
export interface AnalysisOptions {
  dateFrom: string;
  dateTo: string;
  conversationKind?: "all" | "private" | "group";
  conversationId?: string | undefined;
}
export type DailyStatsPage = components["schemas"]["DailyStatsPage"];
export type ConversationStat = components["schemas"]["ConversationStat"];
export type ConversationStatsPage = components["schemas"]["ConversationStatsPage"];

export interface DailyStatsOptions {
  dateFrom?: number;
  dateTo?: number;
}

export interface MessageDaysOptions {
  dateFrom?: number;
  dateTo?: number;
  /** 日界所用的时区偏移，分钟，东为正；默认跟随浏览器所在时区。 */
  utcOffsetMinutes?: number;
}

export interface JobEvent {
  sequence: number;
  payload: JobEventPayload;
}

export interface JobEventOptions {
  lastSequence?: number;
  waitMs?: number;
  signal?: AbortSignal;
}

export interface ArchiveApi {
  bootstrap(): Promise<Bootstrap>;
  getCapabilities(): Promise<DeploymentCapabilities>;
  openRemoteWeb(): Promise<operations["openRemoteWeb"]["responses"][200]["content"]["application/json"]>;
  getRemoteArchiveStatus(): Promise<RemoteArchiveStatus>;
  listRemoteArchiveAccounts(): Promise<RemoteAccountsPage>;
  getAgentAccess(): Promise<AgentAccessStatus>;
  setAgentAccess(enabled: boolean): Promise<AgentAccessStatus>;
  createAgentGrant(accountId: string, scope: AgentChatScope, operationId: string): Promise<AgentAccessGrant>;
  updateAgentGrant(id: string, version: number, operationId: string, scope: AgentChatScope | null): Promise<AgentAccessGrant>;
  issueAgentCredential(id: string, resetOperationId?: string): Promise<{ address: string; token: string }>;
  getAgentConsent(id: string): Promise<{ client_id: string; redirect_uri: string }>;
  completeAgentConsent(id: string, grantId: string | null): Promise<{ redirect_uri: string }>;
  offerAgentLink(id: string, accountId: string): Promise<{ code: string }>;
  bindAgentLink(accountId: string, code: string, localGrantId?: string, version?: number): Promise<AgentAccessGrant>;
  retryAgentLink(id: string): Promise<AgentAccessGrant>;
  discardAgentLinkEdit(id: string): Promise<void>;
  getAgentAdditions(ticket: string): Promise<{ grant: AgentAccessGrant; conversation_ids: string[] }>;
  resolveAgentAdditions(ticket: string, allow: boolean): Promise<AgentAccessGrant>;
  createAgentSelectionHandoff?(input: CreateAgentSelectionHandoffRequest): Promise<AgentSelectionHandoff>;
  listRemoteConversations(options?: RemoteListOptions): Promise<RemoteConversationPage>;
  /**
   * 一条远程会话的身份（记录模型 v6，PSU-2.44）。
   *
   * 存在的理由是**不必先在列表里把它翻出来**：靠列表取名会让标题取决于读者
   * 恰好加载过哪几页，一改过滤词就是另一份缓存，正在读的那条会话当场退化成
   * 不透明标识。远端到不了 v6 答 QUERY_INVALID，归档里没有这条会话答 NOT_FOUND
   * ——两种都是确定性的答案，调用方据此退级取名而不是报错。
   */
  getRemoteConversation(
    conversationId: string,
    options?: RemoteConversationOptions,
  ): Promise<RemoteConversationSummary>;
  /**
   * 一页群成员（记录模型 v8，PSU-2.47）。
   *
   * 远端到不了 v8 时答 QUERY_INVALID，**而不是空名单**：空名单是一句断言
   * （「这个群没有别人」），而实情是「这一端还没有名单这回事」。调用方据此
   * 把抽屉整个关掉并说明原因，而不是画一个「0 人」的群。
   */
  listRemoteConversationMembers(
    conversationId: string,
    options?: RemoteListOptions,
  ): Promise<RemoteConversationMembersPage>;
  listRemoteConversationMessages(
    conversationId: string,
    options?: RemoteListOptions,
  ): Promise<RemoteMessagePage>;
  /**
   * 定位到一条远程记录的上下文（记录模型 v9）。形状与本机 `getMessageWindow`
   * 相同，所以两端共用同一个组合式；远端够不到 v9 时抛
   * `REMOTE_RECORD_MODEL_TOO_OLD`，调用方据此退回「进入视野时才高亮」。
   */
  getRemoteMessageWindow(
    conversationId: string,
    anchorMessageId: string,
    options?: RemoteMessageWindowOptions,
  ): Promise<RemoteMessageWindow>;
  searchRemoteArchive(
    q: string | null,
    options?: RemoteSearchOptions,
  ): Promise<RemoteSearchPage>;
  remoteSemanticSearch(
    q: string,
    options?: RemoteSemanticSearchOptions,
  ): Promise<SemanticSearchPage>;
  getRemoteSemanticConfig(): Promise<SemanticConfig>;
  updateRemoteSemanticConfig(input: SemanticConfigUpdate): Promise<SemanticConfig>;
  testRemoteSemanticConfig(input: SemanticConfigUpdate): Promise<SemanticConfigVerification>;
  getRemoteSemanticStatus(): Promise<SemanticStatus>;
  rebuildRemoteSemanticIndex(input?: SemanticRebuildRequest): Promise<SemanticStatus>;
  getRemoteUpdateStatus(): Promise<ServerUpdateStatus>;
  updateRemoteUpdatePreferences(input: ServerUpdatePreferencesRequest): Promise<ServerUpdateStatus>;
  checkRemoteUpdates(trigger?: UpdateCheckTrigger): Promise<ServerUpdateStatus>;
  postponeRemoteUpdateReminder(version: string, until?: number): Promise<ServerUpdateStatus>;
  applyRemoteUpdate(input: ServerUpdateApplyRequest): Promise<ServerUpdateStatus>;
  rollbackRemoteUpdate(input: ServerUpdateRollbackRequest): Promise<ServerUpdateStatus>;
  localSemanticSearch(
    q: string,
    options?: RemoteSemanticSearchOptions,
  ): Promise<SemanticSearchPage>;
  getLocalSemanticConfig(): Promise<LocalSemanticConfig>;
  updateLocalSemanticConfig(input: LocalSemanticConfigUpdate): Promise<LocalSemanticConfig>;
  testLocalSemanticConfig(input: LocalSemanticConfigUpdate): Promise<SemanticConfigVerification>;
  getLocalSemanticStatus(options?: { probeRemote?: boolean }): Promise<LocalSemanticStatus>;
  rebuildLocalSemanticIndex(input?: SemanticRebuildRequest): Promise<LocalSemanticStatus>;
  getRemoteAttachmentUrl(blobId: string, options?: MediaRequestOptions): Promise<RemoteAttachmentUrl>;
  /**
   * 入参是**主工件**的标识（`attachment_refs` 里那一个）。缩略图自己的标识由
   * 服务端派生,不走线——所以记录格式一个字节都不用改。
   *
   * 没有缩略图时答 404 `THUMBNAIL_UNAVAILABLE`,那是常态之一而不是故障。
   */
  getRemoteAttachmentThumbnailUrl(blobId: string, options?: MediaRequestOptions): Promise<RemoteThumbnailUrl>;
  completeBrowserSetup(bootstrapToken: string, password: string): Promise<BrowserSession>;
  browserSignIn(password: string, secondFactor?: string): Promise<BrowserSession>;
  browserSignOut(): Promise<void>;
  beginTotpEnrollment(password: string): Promise<TotpEnrollment>;
  enableTotp(code: string): Promise<TotpEnabled>;
  disableTotp(password: string, secondFactor: string): Promise<void>;
  listBrowserSessions(): Promise<BrowserSessionPage>;
  recordBrowserClientInfo(info: BrowserClientInfo): Promise<void>;
  revokeBrowserSession(sessionId: string): Promise<void>;
  revokeAllBrowserSessions(): Promise<number>;
  /** PSU-2.221 本机应用锁：锁定时也可调用的状态查询（只说本机这台设备）。 */
  getReauthState(): Promise<ReauthState>;
  createReauthChallenge(purpose: ReauthPurpose): Promise<WebAuthnChallenge>;
  verifyReauth(challengeId: string, credential: WebAuthnCredentialJson): Promise<ReauthState>;
  lockReauth(): Promise<ReauthState>;
  /** 指纹验证不了时用登录口令解锁本机；也打开一个短的管理新鲜窗口。 */
  unlockReauthWithPassword(password: string): Promise<ReauthState>;
  /** 关掉「旧版应用锁已关闭」的一次性提示。 */
  dismissReauthNotice(): Promise<void>;
  putReauthPolicy(enabled: boolean, policyVersion: number): Promise<ReauthState>;
  listPasskeys(): Promise<PasskeyPage>;
  beginPasskeyRegistration(password: string): Promise<WebAuthnChallenge>;
  finishPasskeyRegistration(
    challengeId: string,
    credential: WebAuthnCredentialJson,
    label?: string | null,
  ): Promise<PasskeySummary>;
  deletePasskey(passkeyId: string): Promise<void>;
  listRemoteDevices(): Promise<RemoteDevicePage>;
  revokeRemoteSyncDevice(deviceId: string): Promise<void>;
  getObjectStorageConfig(): Promise<ObjectStorageConfig>;
  confirmBrowserManagement(password: string, secondFactor?: string): Promise<BrowserManagementConfirmation>;
  useAttachmentStorageForBackup(input: SharedBackupRequest): Promise<BackupConfig>;
  disableBrowserBackup(): Promise<BackupConfig>;
  updateBrowserBackupPolicy(input: BrowserBackupPolicy): Promise<BackupConfig>;
  testObjectStorageConfig(
    input: ObjectStorageConfigUpdate,
  ): Promise<ObjectStorageVerification>;
  updateObjectStorageConfig(
    input: ObjectStorageConfigUpdate,
  ): Promise<ObjectStorageConfig>;
  restoreObjectStorageGeneration(storageGeneration: number): Promise<ObjectStorageConfig>;
  getBackupConfig(): Promise<BackupConfig>;
  testBackupConfig(input: BackupConfigUpdate): Promise<BackupVerification>;
  updateBackupConfig(input: BackupConfigUpdate): Promise<BackupConfig>;
  listBackupRuns(): Promise<BackupRunList>;
  requestBackupRun(): Promise<BackupRunList>;
  getLatestBackup(): Promise<BackupDownload>;
  /** 在线分享（PSU-2.181/2.182）。两端同路径：本机经已配对的远端，远程网页走自己的 BFF。 */
  createShare(input: ShareDraftRequest): Promise<RemoteShare>;
  uploadShareObject(token: string, attachmentId: string, content: Blob): Promise<void>;
  finalizeShare(token: string): Promise<RemoteShare>;
  listShares(): Promise<RemoteShare[]>;
  extendShare(token: string): Promise<RemoteShare>;
  deleteShare(token: string): Promise<void>;
  /** 对方打开链接时那一次读（PSU-2.183）。不需要任何身份；失效答 SHARE_GONE。 */
  getPublicShare(token: string, options?: { countView?: boolean }): Promise<PublicShare>;
  probeSources(): Promise<SourceProbe>;
  openSourceDataAccessHelper?(
    action: "settings" | "reveal_app",
  ): Promise<{ status: "opened" | "unavailable" }>;
  listSources(): Promise<SourcePage>;
  listSourceKeys(): Promise<components["schemas"]["StoredSourceKeyPage"]>;
  saveManualMessageKey(sourceId: string, key: string): Promise<void>;
  saveManualImageKey(sourceId: string, aes: string, xor: string): Promise<void>;
  displaySourceKey(sourceId: string, kind: SourceKeyKind, token: string, signal: AbortSignal):
    Promise<components["schemas"]["KeyDisplayEnvelope"]>;
  listSourceConversations(
    sourceId: string,
    query: { q?: string; offset?: number; limit?: number },
  ): Promise<SourceConversationPage>;
  acquireKey(sourceId: string, method: string, userConsent: boolean): Promise<void>;
  /** 读取当前调试器取钥的实时阶段与已耗时（PSU-2.322）。仅本机端实现。 */
  getKeyAcquisitionStatus?(): Promise<KeyAcquisitionStatus>;
  deleteKey(sourceId: string): Promise<void>;
  getLocalRefresh?(accountId: string, conversationId?: string | null): Promise<LocalRefreshStatus>;
  requestLocalRefresh?(accountId: string, conversationId: string | null, automatic: boolean): Promise<LocalRefreshStatus>;
  setLocalRefreshEnabled?(enabled: boolean): Promise<{ enabled: boolean }>;
  createImport(accountId: string, options?: ImportOptions): Promise<string>;
  retryImport(jobId: string, accountId: string): Promise<string>;
  listJobs(accountId: string): Promise<Job[]>;
  getJob(jobId: string, accountId: string): Promise<Job>;
  pauseJob(jobId: string, accountId: string): Promise<Job>;
  resumeJob(jobId: string, accountId: string): Promise<Job>;
  cancelJob(jobId: string, accountId: string): Promise<Job>;
  readJobEvents(
    jobId: string,
    accountId: string,
    onEvent: (event: JobEvent) => void,
    options?: JobEventOptions,
  ): Promise<number>;
  listConversations(
    accountId: string,
    options?: ConversationListOptions,
  ): Promise<ConversationPage>;
  getConversation(conversationId: string, accountId: string): Promise<ConversationDetail>;
  excludeConversation(
    conversationId: string,
    accountId: string,
  ): Promise<ConversationExclusionResult>;
  restoreConversation(
    conversationId: string,
    accountId: string,
  ): Promise<ConversationExclusionResult>;
  listConversationMembers(
    conversationId: string,
    accountId: string,
    options?: MessageListOptions,
  ): Promise<ConversationMemberPage>;
  getContact(contactId: string, accountId: string): Promise<ContactSummary>;
  listConversationMessages(
    conversationId: string,
    accountId: string,
    options?: MessageListOptions,
  ): Promise<MessagePage>;
  getMessageWindow(
    conversationId: string,
    accountId: string,
    anchorMessageId: string,
    options?: MessageWindowOptions,
  ): Promise<MessageWindow>;
  searchInConversation(
    conversationId: string,
    accountId: string,
    q: string,
    options?: ConversationSearchOptions,
  ): Promise<SearchPage>;
  getConversationMessageDays(
    conversationId: string,
    accountId: string,
    options?: MessageDaysOptions,
  ): Promise<string[]>;
  retryAttachment(attachmentId: string, accountId: string, options?: MediaRequestOptions): Promise<AttachmentSummary>;
  /**
   * `audioFormat: "mp3"` 只对语音有效（PSU-2.178，本机端才有）：把解好的语音现转成
   * mp3，给压缩包导出用。对别的类型后端答 QUERY_INVALID。
   */
  getAttachmentContent(
    attachmentId: string,
    accountId: string,
    options?: MediaRequestOptions & { audioFormat?: "mp3" },
  ): Promise<Blob>;
  /**
   * 微信自带的缩略图字节（KB 量级）。
   *
   * 没有缩略图时后端答 404 `THUMBNAIL_UNAVAILABLE`——那是常态之一而不是故障,
   * 调用方应静默回退 `getAttachmentContent`。
   */
  getAttachmentThumbnail(attachmentId: string, accountId: string, options?: MediaRequestOptions): Promise<Blob>;
  searchMessages(accountId: string, q: string, options?: SearchOptions): Promise<SearchPage>;
  /**
   * 发送人名录（PSU-2.66）：全局搜索的「发送人」维度点开的就是它。
   *
   * 名字一直在归档的 `contacts` 里，只是从来没有端点把它列出来，于是那个筛选框
   * 只能手输 uid。不含命中数——那要对全账号消息做 GROUP BY，实测 21.8 秒。
   */
  listContacts(
    accountId: string,
    options?: ContactDirectoryOptions,
  ): Promise<ContactDirectoryPage>;
  estimateExport(scope: ExportScope): Promise<ExportEstimate>;
  createExport(scope: ExportScope, format: ExportFormat): Promise<ExportCreated>;
  listExports(accountId: string): Promise<ExportSummary[]>;
  getExport(exportId: string, accountId: string): Promise<ExportSummary>;
  deleteExport(exportId: string, accountId: string): Promise<ExportDeletion>;
  previewExport(scope: ExportScope, page?: { limit: number; cursor?: string }): Promise<MessagePage>;
  getExportReport(exportId: string, accountId: string): Promise<ExportReport>;
  downloadExport(exportId: string, accountId: string): Promise<Blob>;
  openExportFolder(exportId: string, accountId: string): Promise<void>;
  getDailyStats(accountId: string, options?: DailyStatsOptions): Promise<DailyStatsPage>;
  getAnalysis(accountId: string, options: AnalysisOptions): Promise<AnalysisPage>;
  getConversationStats(accountId: string, limit?: number): Promise<ConversationStatsPage>;
  getCacheStatus(accountId: string): Promise<CacheStatus>;
  previewCacheCleanup(accountId: string, category: CacheCategory): Promise<CacheUsage>;
  cleanupCache(accountId: string, category: CacheCategory): Promise<CacheCleanupResult>;
  /** 这个归档的检索索引处在哪一步，以及开启它要付多少代价（PSU-2.88）。 */
  getSearchIndexState(accountId: string): Promise<SearchIndexState>;
  /** 开启全文检索并开始建索引；建索引在后台分片进行，这里立即返回。 */
  initializeSearchIndex(accountId: string): Promise<SearchIndexState>;
  /** 关掉全文检索并删除索引结构。不删任何消息。 */
  deleteSearchIndex(accountId: string): Promise<SearchIndexState>;
  getAppSettings(): Promise<AppSettings>;
  /**
   * 「程序挂着就自己同步」的当前状态（PSU-2.133）。
   *
   * 与 `getAppSettings` 分开是因为它不只是设置：`state`、`next_run_at`、
   * `current_cycle` 每一轮都在动，而设置那份文档是静的。
   */
  getAutoSync(): Promise<AutoSyncStatus>;
  updateAutoSync(input: {
    enabled: boolean;
    intervalMinutes: number;
    includeOriginals: boolean;
  }): Promise<AutoSyncStatus>;
  getAutostartStatus(): Promise<AutostartStatus>;
  updateAutostart(input: { enabled: boolean; startHidden: boolean }): Promise<AutostartStatus>;
  openAutostartSystemSettings(): Promise<SystemOpenResult>;
  getUninstallPreview(): Promise<UninstallPreview>;
  startUninstall(input: {
    mode: UninstallRequest["mode"];
    confirm: boolean;
    confirmationPhrase?: string | null;
  }): Promise<UninstallAccepted>;
  openUninstallDataDir(): Promise<SystemOpenResult>;
  updateAppSettings(
    mediaCacheQuotaBytes: number,
    autoUpdateEnabled: boolean,
    stickerFetchEnabled: boolean,
  ): Promise<AppSettings>;
  /**
   * 转写那两个开关走自己的资源，和自动同步一个道理：`updateAppSettings`
   * 是整体替换、按位置传三个值，把转写塞进去就意味着改一次主题设置
   * 可能顺手把「把录音发出去」打开。
   */
  updateTranscriptionSettings(input: {
    enabled: boolean;
    autoNew: boolean;
  }): Promise<AppSettings>;
  getTranscriptionCredentials(): Promise<TranscriptionCredentials>;
  /**
   * 先验后存，服务端一个动作。验不过时抛 `ArchiveApiError`，`code` 是
   * `TRANSCRIPTION_CREDENTIALS_REJECTED`，`message` 是厂商的稳定代号——
   * 界面靠那个代号决定说哪一句，而不是把厂商原文贴到屏幕上。
   */
  putTranscriptionCredentials(input: {
    secretId: string;
    secretKey: string;
  }): Promise<TranscriptionCredentials>;
  deleteTranscriptionCredentials(): Promise<TranscriptionCredentials>;
  getUpdateStatus(): Promise<UpdateStatus>;
  markLaunchHealthy(): Promise<{ healthy: boolean }>;
  setUpdateChannel(channel: "stable" | "preview"): Promise<UpdateStatus>;
  checkForUpdates(trigger?: UpdateCheckTrigger): Promise<UpdateStatus>;
  postponeUpdateReminder(version: string, until?: number): Promise<UpdateStatus>;
  applyUpdate(version: string): Promise<UpdateStatus>;
  /** 已经下载验证好的那一版，现在退出去装（PSU-2.173）。 */
  installUpdateNow(version: string): Promise<UpdateStatus>;
  rollbackUpdate(): Promise<UpdateStatus>;
  getSyncHealth(accountId: string): Promise<SyncHealth>;
  getFailedAttachmentUploads(
    accountId: string,
    options?: { errorCode?: string | null; limit?: number },
  ): Promise<FailedAttachmentUploadSummary>;
  runSync(accountId: string): Promise<ManualSyncResult>;
  /**
   * 一个按钮跑完四段上传：正文 → 缩略图 → 头像 → 原图（PSU-2.70）。
   *
   * 与 `runSync` 并存而不是取代它：后者是「只把正文推上去」的最短路径。
   */
  createSyncJob(input: {
    accountId: string;
    includeOriginals: boolean;
    /** 用户看过「远端还剩多少」之后仍然选择继续（PSU-2.104）。 */
    allowLowSpace?: boolean;
  }): Promise<{ job_id: string }>;
  /** 这个会话从最早到哪天已全部在远端、建议清到哪天（PSU-2.186）。仅本机。 */
  getWechatCleanupReadiness(
    conversationId: string,
    accountId: string,
    keepMonths: WechatCleanupKeepMonths,
  ): Promise<WechatCleanupReadiness>;
  /**
   * 清理前的「先同步」（PSU-2.190）：正文按账号，原图只传这个会话要清的那一段。
   * 进度与普通同步作业一样用 `getJob` 取。
   */
  startWechatCleanupSync(
    conversationId: string,
    accountId: string,
    keepMonths: WechatCleanupKeepMonths,
  ): Promise<{ job_id: string }>;
  /** 已接入的机器给下一台签发一次性配对码（PSU-2.68）。 */
  issuePairingCode(): Promise<IssuedPairingCode>;
  /** 未接入的机器兑换配对码；令牌进本机受保护存储，不回到这里。 */
  redeemPairingCode(input: {
    baseUrl: string;
    pairingCode: string;
    deviceName: string;
  }): Promise<PairedDevice>;
  getStorageOverview(accountId: string): Promise<StorageOverview>;
  unloadMediaCache(accountId: string): Promise<StorageUnloadResult>;
  /**
   * 把一条用户反馈交给外部反馈平台。**只有本地端有这条**。
   *
   * 不带 `project_id`：项目标识是那台机器的配置，由后端注入。走后端而不是从页面
   * 直连，是因为打包形态 SPA 的 CSP 是 `connect-src 'self'`，而且本仓外网请求
   * 一律由后端出。远程端不认领 `feedback` 能力，入口在那一端不出现。
   *
   * 被上游拒收时抛的 `ArchiveApiError` 带 `code === "FEEDBACK_UPSTREAM_REJECTED"`
   * 与 `rejectedPatterns`（命中的隐私模式**名字**），调用方据此指出该改哪里。
   */
  submitFeedback(input: FeedbackSubmission): Promise<FeedbackReceipt>;
  /**
   * 读取只读环境体检与最近一次故障诊断摘要（`diag.v1`，PSU-2.313 本地端；PSU-2.337 扩展至已登录自托管远程端）。
   */
  getDiagnosticsSummary?(): Promise<DiagnosticsSummary>;
  /** 本地按需「反馈问题处理助手」配置与引擎状态（仅本地桌面端，PSU-2.338）。 */
  getDiagAssistantStatus?(): Promise<DiagAssistantStatus>;
  /** 更新本地问题处理助手通道与加密 BYOK 配置（仅本地桌面端，PSU-2.338）。 */
  updateDiagAssistantSettings?(
    input: DiagAssistantSettingsUpdate,
  ): Promise<DiagAssistantStatus>;
  /** 执行 0-Token 本地只读预检与知识库匹配（仅本地桌面端，PSU-2.338）。 */
  runDiagAssistantPreflight?(
    input?: DiagAssistantPreflightRequest,
  ): Promise<DiagAssistantPreflightResponse>;
  /** 发起按需 AI 只读排查（仅本地桌面端，PSU-2.338）。 */
  runDiagAssistantDiagnose?(
    input: DiagAssistantDiagnoseRequest,
  ): Promise<DiagAssistantDiagnoseResponse>;
  /** 发起实时 SSE 流式多轮 AI 只读排查（仅本地桌面端，PSU-2.338 / widget 0.4.0）。 */
  streamDiagAssistantDiagnose?(
    input: DiagAssistantDiagnoseRequest,
    signal?: AbortSignal,
  ): Promise<Response>;
  /** 确认或拒绝 L3 只读诊断脚本并续跑（仅本地桌面端，PSU-2.338）。 */
  resolveDiagAssistantScriptApproval?(
    input: DiagAssistantApproveScriptRequest,
  ): Promise<DiagAssistantDiagnoseResponse>;
  /** 确认或拒绝 L3 只读诊断脚本后的实时 SSE 续跑流（仅本地桌面端，PSU-2.338 / widget 0.4.0）。 */
  streamDiagAssistantScriptApproval?(
    input: DiagAssistantApproveScriptRequest,
    signal?: AbortSignal,
  ): Promise<Response>;
  /** 检查按需 Sidecar 插件清单与签名状态（仅本地桌面端，PSU-2.338）。 */
  checkDiagAssistantPlugin?(): Promise<DiagAssistantPluginCheckResponse>;
  /** 按需验签并安装 Sidecar 插件（仅本地桌面端，PSU-2.338）。 */
  installDiagAssistantPlugin?(): Promise<DiagAssistantStatus>;
  /** 列出当前账号的本地微信收藏（PSU-2.317）。仅本地端实现。 */
  listFavorites?(
    accountId: string,
    options?: FavoriteListOptions,
  ): Promise<FavoriteListResponse>;
  /** 立即增量刷新当前账号的本地微信收藏（PSU-2.317）。仅本地端实现。 */
  refreshFavorites?(accountId: string): Promise<FavoriteRefreshResponse>;
  /** 查询当前账号未缓存收藏统计、聊天归档可回填数与微信手动点开位置指引（PSU-2.324）。仅本地端实现。 */
  getFavoritesPreloadSummary?(
    accountId: string,
    options?: { signal?: AbortSignal },
  ): Promise<FavoritePreloadSummary>;
  /** 零点击从聊天归档静默回填同源收藏附件（PSU-2.318）。仅本地端实现。 */
  backfillFavoritesFromChat?(accountId: string): Promise<FavoriteBackfillResponse>;
  /** 读取当前收藏目录监听会话状态（PSU-2.324）。仅本地端实现。 */
  getFavoritesPreloadSession?(options?: { signal?: AbortSignal }): Promise<FavoritePreloadSession>;
  /** 启动后台目录监听（被动轮询缓存目录，不操控微信窗口，PSU-2.324）。仅本地端实现。 */
  startFavoritesPreload?(input: {
    accountId: string;
    mode: "watch_only";
  }): Promise<FavoritePreloadSession>;
  /** 暂停正在运行的收藏目录监听会话（PSU-2.324）。仅本地端实现。 */
  pauseFavoritesPreload?(): Promise<FavoritePreloadSession>;
  /** 恢复已暂停的收藏目录监听会话（PSU-2.324）。仅本地端实现。 */
  resumeFavoritesPreload?(): Promise<FavoritePreloadSession>;
  /** 停止当前收藏目录监听会话（PSU-2.324）。仅本地端实现。 */
  stopFavoritesPreload?(): Promise<FavoritePreloadSession>;
  /** 读取单条微信收藏详情与附件/快照状态（PSU-2.317）。仅本地端实现。 */
  getFavorite?(
    favoriteId: string,
    accountId: string,
    options?: { signal?: AbortSignal },
  ): Promise<FavoriteDetail>;
  /** 读取单条收藏附件（或缩略图）字节流（PSU-2.317）。仅本地端实现。 */
  getFavoriteAttachment?(
    favoriteId: string,
    attachmentId: string,
    accountId: string,
    options?: MediaRequestOptions & { variant?: "original" | "thumbnail" },
  ): Promise<Blob>;
  /** 用户主动触发单篇公众号文章正文留存（PSU-2.317）。仅本地端实现。 */
  fetchFavoriteArticleSnapshot?(
    favoriteId: string,
    accountId: string,
  ): Promise<FavoriteArticleSnapshot>;
  /** 导出单条或多条微信收藏为 Markdown / ZIP（PSU-2.317）。仅本地端实现。 */
  exportFavoritesMarkdown?(
    accountId: string,
    input: { favoriteIds: string[]; includeMedia?: boolean },
  ): Promise<FavoriteMarkdownExportResult>;
  /** 本地收藏语义检索（PSU-2.317 二期，默认关闭零开销）。 */
  searchLocalFavoritesSemantic?(
    accountId: string,
    q: string,
    options?: FavoriteSemanticSearchOptions,
  ): Promise<FavoriteSemanticSearchPage>;
  /** 列出远端已同步的微信收藏（自托管 SQLite v19，PSU-2.317 二期）。 */
  listRemoteFavorites?(
    options?: RemoteFavoriteListOptions,
  ): Promise<FavoriteListResponse>;
  /** 读取远端单条微信收藏详情（自托管 SQLite v19，PSU-2.317 二期）。 */
  getRemoteFavorite?(
    favoriteId: string,
    options?: { sourceAccountId?: string | null; signal?: AbortSignal },
  ): Promise<FavoriteDetail>;
  /** 导出远端单条或多条微信收藏为 Markdown / ZIP（PSU-2.317 二期）。 */
  exportRemoteFavoritesMarkdown?(input: {
    favoriteIds: string[];
    includeMedia?: boolean;
    sourceAccountId?: string | null;
  }): Promise<FavoriteMarkdownExportResult>;
  /** 远端收藏语义检索（自托管 SQLite v19，PSU-2.317 二期）。 */
  searchRemoteFavoritesSemantic?(
    q: string,
    options?: FavoriteSemanticSearchOptions & { sourceAccountId?: string | null },
  ): Promise<FavoriteSemanticSearchPage>;
  /**
   * 给**不经过本封装**的同源请求用的那个 `fetch`：反馈 widget 自己发的配置取数
   * （`configUrl`）与回执页补写联系方式（`contactUrl`）。
   *
   * ## 为什么要有它
   *
   * 本机后端配了 `--api-token` 时，每一条 `/api/` 请求都要带 `X-Archive-Token`，
   * 否则 401（`http_api.py` 的 `verify_api_token`）。本封装里的每一个方法都带，
   * 而 widget 的那两条请求是它**自己**用 `fetch` 发的——不经过这里就不带，于是：
   *
   * - 配置取数静默 401 → widget 退回内置保守值 → 页面地址里的 `wxid_…` 不再被
   *   项目自己的 `rejectPatterns` 洗掉 → 提交被平台 100% 拒收（2026-09-22 那条
   *   P0 无症状复活）；
   * - 补写联系方式恒 401 → 回执页上一颗永远存不上的「保存」。
   *
   * 所以令牌只能从**这里**交出去（它只活在本封装的闭包里，不写进任何存储），
   * widget 那边以 `fetchImpl` 接上。
   *
   * ## 只对同源加
   *
   * 解析后的地址与页面不同源时**原样放行、不加令牌**：哪天有人把 `configUrl`
   * 指到平台域名上，这个本机令牌不能跟着出网。
   *
   * 与本封装其余方法不同，它**不翻译错误**：网络层失败仍是那个 `TypeError`
   * （widget 靠它认「离线」），HTTP 错误仍是一个普通的 `Response`（widget 要读
   * 平台的 `{error}` 认出隐私拒收）。401 也**不**触发 `onUnauthenticated`——
   * 补写那条的 401 是平台说「这把 capability 不对」，不是本机会话过期。
   *
   * 可选只因为测试里的替身一大堆；真实现（`createArchiveApi`）一定给。
   */
  sameOriginFetch?: typeof globalThis.fetch;
  /** 回收前的账：能删多少、能腾多少、够不够跑 VACUUM（PSU-2.88）。 */
  previewStorageReclaim(accountId: string): Promise<StorageReclaimPreview>;
  /** 执行回收。分钟级，所以返回一个可轮询的作业。 */
  startStorageReclaim(accountId: string): Promise<{ job_id: string }>;
}

export class ArchiveApiError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly recommendedAction: PublicError["recommended_action"];
  readonly jobId: string | null;
  /**
   * 还要等多少秒才能再试，来自标准 `Retry-After` 头。
   *
   * 走 HTTP 头而不是错误体：`Error` 是所有端点共用的形状，为登录退避一处给它
   * 加字段，会让每一条错误响应都多带一个恒为 null 的键。
   */
  readonly retryAfterSeconds: number | null;

  /**
   * 反馈被上游拒收时，命中的隐私模式**名字**（`wxid`、`phone`）；其余情况恒为空。
   *
   * 与 `retryAfterSeconds` 同一个道理：它来自错误体里与 `error` **并列**的那一段
   * （契约的 `FeedbackRejection`），而不是共用信封里的字段——`Error` 是所有端点
   * 共用的形状，为一条端点给它加字段会让每一条错误响应都多带一个恒空的键。
   *
   * 是模式的名字，不是命中的那段文字：后端按字符集白名单过一遍才透传，所以
   * 这里拿到的东西不含用户写的任何内容。
   */
  readonly rejectedPatterns: readonly string[];

  /** 上游拒收时透传的白名单错误码（例如 `FEEDBACK_DIAGNOSTIC_INVALID`）；其余情况为 null。 */
  readonly upstreamErrorCode: string | null;

  constructor(
    error: PublicError,
    retryAfterSeconds: number | null = null,
    rejectedPatterns: readonly string[] = [],
    upstreamErrorCode: string | null = null,
  ) {
    super(error.message);
    this.name = "ArchiveApiError";
    this.code = error.code;
    this.retryable = error.retryable;
    this.retryAfterSeconds = retryAfterSeconds;
    this.recommendedAction = error.recommended_action ?? null;
    this.jobId = error.job_id ?? null;
    this.rejectedPatterns = rejectedPatterns;
    this.upstreamErrorCode = upstreamErrorCode;
  }

  toJSON(): object {
    return {
      name: this.name,
      code: this.code,
      message: this.message,
      retryable: this.retryable,
      recommendedAction: this.recommendedAction,
      jobId: this.jobId,
    };
  }
}

interface ArchiveApiOptions {
  baseUrl?: string;
  apiToken?: string;
  fetch?: typeof globalThis.fetch;
  /**
   * 远程端会话失效时的唯一拦截点。
   *
   * 会话可能在任何一次请求上过期，而不只是在导航时。没有这个钩子，用户会停在
   * 一个所有面板都写着「加载失败」的界面上，看不出真因是「该重新登录了」。
   */
  onUnauthenticated?: () => void;
  /**
   * 日常解锁（PSU-2.213）开启后，会话仍在但私人接口答 423 `REMOTE_REAUTH_REQUIRED`。
   * 与「该重新登录」是两回事：这里要去锁定页，而不是登录页。
   */
  onReauthRequired?: () => void;
}

/**
 * 压根没拿到响应时的兜底。
 *
 * 文案里**不能出现「本地」**：同一份前端也跑在远程端（手机浏览器），那时归档
 * 服务在另一台机器上，「本地归档服务连不上」既指错了对象，也把用户支到一个
 * 他此刻查不了的地方。两种部署都成立的说法只有这一句——而这一层拿不到
 * `deployment`（能力清单自己就可能是失败的那一次请求）。
 */
const fallbackError = (): PublicError => ({
  code: "SERVICE_UNAVAILABLE",
  message: "暂时无法连接归档服务，请检查网络或确认服务正在运行后重试。",
  retryable: true,
  recommended_action: "retry",
  job_id: null,
  details_ref: null,
});

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

/** 这个请求地址按页面解析之后与页面同源吗。解析不了一律按「不同源」处理。 */
const isSameOrigin = (input: RequestInfo | URL): boolean => {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  try {
    return new URL(raw, location.href).origin === location.origin;
  } catch {
    return false;
  }
};

const isAbortError = isMediaCancellation;

const publicErrorFrom = (value: unknown): PublicError => {
  if (!isRecord(value) || !isRecord(value.error)) {
    return fallbackError();
  }
  const error = value.error;
  if (
    typeof error.code !== "string" ||
    typeof error.message !== "string" ||
    typeof error.retryable !== "boolean"
  ) {
    return fallbackError();
  }
  const action = error.recommended_action;
  const recommendedAction =
    action === "close_wechat" ||
    action === "reselect_source" ||
    action === "retry" ||
    action === "check_disk_space"
      ? action
      : null;
  return {
    code: error.code,
    message: error.message,
    retryable: error.retryable,
    recommended_action: recommendedAction,
    job_id: typeof error.job_id === "string" ? error.job_id : null,
    details_ref: null,
  };
};

/**
 * 错误体里与 `error` 并列的那段拒收理由，没有就是空数组。
 *
 * 放在这一层而不是塞进 `submitFeedback` 自己：`unwrapWith` 本来就拿得到整个
 * 响应体，多一个端点要透传别的并列字段时也是同一处。形状不对一律当没有——
 * 这是从网络上来的东西，不是本地类型能保证的。
 */
const rejectedPatternsFrom = (value: unknown): readonly string[] => {
  if (!isRecord(value) || !isRecord(value.upstream)) return [];
  const patterns = value.upstream.patterns;
  if (!Array.isArray(patterns)) return [];
  return patterns.filter((item): item is string => typeof item === "string");
};

const upstreamErrorCodeFrom = (value: unknown): string | null => {
  if (!isRecord(value) || !isRecord(value.upstream)) return null;
  const code = value.upstream.error;
  return typeof code === "string" && /^[A-Za-z0-9_.-]{1,128}$/.test(code) ? code : null;
};

const retryAfterFrom = (response: Response): number | null => {
  const raw = response.headers.get("Retry-After");
  if (raw === null) return null;
  const seconds = Number.parseInt(raw, 10);
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
};

const responseRequestMeta = new WeakMap<Response, { method: string; url: string }>();

const requestUrlFrom = (input: RequestInfo | URL): string => {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.toString();
  return input.url;
};

const requestMethodFrom = (input: RequestInfo | URL, init?: RequestInit): string => {
  if (typeof init?.method === "string" && init.method.trim() !== "") return init.method;
  if (input instanceof Request && input.method) return input.method;
  return "GET";
};

const throwEnvelopeError = (
  errorBody: unknown,
  response: Response,
  onUnauthenticated?: () => void,
  onReauthRequired?: () => void,
): never => {
  const error = new ArchiveApiError(
    publicErrorFrom(errorBody),
    retryAfterFrom(response),
    rejectedPatternsFrom(errorBody),
    upstreamErrorCodeFrom(errorBody),
  );
  const meta = responseRequestMeta.get(response);
  recordLastApiError({
    code: error.code,
    status: response.status,
    method: meta?.method ?? "UNKNOWN",
    url: meta?.url || response.url,
  });
  if (error.code === "REMOTE_SIGN_IN_REQUIRED") onUnauthenticated?.();
  if (error.code === "REMOTE_REAUTH_REQUIRED") onReauthRequired?.();
  throw error;
};

const unwrapWith =
  (onUnauthenticated?: () => void, onReauthRequired?: () => void) =>
  <T>(result: { data?: T; error?: unknown; response: Response }): T => {
    if (result.data !== undefined) {
      return result.data;
    }
    return throwEnvelopeError(result.error, result.response, onUnauthenticated, onReauthRequired);
  };

const jobStatuses: ReadonlySet<Job["status"]> = new Set([
  "queued",
  "running",
  "pausing",
  "paused",
  "interrupted",
  "completed",
  "failed",
  "cancelled",
]);

const isNullableString = (value: unknown): value is string | null =>
  value === null || typeof value === "string";

const isJobEventPayload = (value: unknown): value is JobEventPayload => {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.job_id === "string" &&
    typeof value.event_type === "string" &&
    typeof value.status === "string" &&
    jobStatuses.has(value.status as Job["status"]) &&
    isNullableString(value.stage) &&
    typeof value.progress_current === "number" &&
    (value.progress_total === null || typeof value.progress_total === "number") &&
    typeof value.stage_progress_current === "number" &&
    (value.stage_progress_total === null || typeof value.stage_progress_total === "number") &&
    (value.stage_progress_unit === null ||
      value.stage_progress_unit === "bytes" ||
      value.stage_progress_unit === "items") &&
    (value.stage_started_at === null || typeof value.stage_started_at === "number") &&
    isNullableString(value.error_code) &&
    typeof value.created_at === "number"
  );
};

const parseFrame = (frame: string): JobEvent | null => {
  let sequence: number | null = null;
  let eventType = "message";
  const dataLines: string[] = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line.startsWith("id:")) {
      const parsed = Number.parseInt(line.slice(3).trim(), 10);
      sequence = Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
    } else if (line.startsWith("event:")) {
      eventType = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (eventType !== "job" || sequence === null || dataLines.length === 0) {
    return null;
  }
  const payload: unknown = JSON.parse(dataLines.join("\n"));
  if (!isJobEventPayload(payload)) {
    throw new ArchiveApiError({
      code: "QUERY_INVALID",
      message: "任务进度格式无效，请重新获取任务状态。",
      retryable: true,
      recommended_action: "retry",
      job_id: null,
      details_ref: null,
    });
  }
  return { sequence, payload };
};

export const createArchiveApi = (options: ArchiveApiOptions = {}): ArchiveApi => {
  const unwrap = unwrapWith(options.onUnauthenticated, options.onReauthRequired);
  const throwResponseError = async (response: Response): Promise<never> => {
    const body: unknown = await response.json().catch(() => null);
    return throwEnvelopeError(body, response, options.onUnauthenticated, options.onReauthRequired);
  };
  const apiToken = options.apiToken;
  const requestHeaders = (): HeadersInit =>
    apiToken ? { "X-Archive-Token": apiToken } : {};
  const rawFetch = options.fetch ?? globalThis.fetch;
  const sameOriginFetch: typeof globalThis.fetch = (input, init) => {
    if (!apiToken || !isSameOrigin(input)) return rawFetch(input, init);
    // `Headers` 合并而不是整个替换：widget 自己的 `accept` / `content-type` /
    // `authorization`（补写那条的 owner capability）都得原样留着。
    const headers = new Headers(
      init?.headers ?? (input instanceof Request ? input.headers : undefined),
    );
    headers.set("X-Archive-Token", apiToken);
    return rawFetch(input, { ...init, headers });
  };
  // fetch 只在压根没拿到响应时 reject：本地服务没起来、开发代理断连。
  // 不在这里翻译成 ArchiveApiError，视图拿到的就是一个裸 TypeError，
  // 于是各自套用「XX 加载失败」的兜底文案，把「服务连不上」说成「搜索坏了」。
  const fetchImpl: typeof globalThis.fetch = async (input, init) => {
    const reqUrl = requestUrlFrom(input);
    const reqMethod = requestMethodFrom(input, init);
    try {
      const response = await rawFetch(input, init);
      if (!response.ok) {
        responseRequestMeta.set(response, { method: reqMethod, url: reqUrl });
      }
      try {
        const url = new URL(reqUrl, "https://example.invalid");
        if (url.pathname === "/api/v1/search" || url.pathname === "/api/v1/remote/search") noteSearchHeaders(response);
      } catch { /* Diagnostic metadata must never change a successful response. */ }
      return response;
    } catch (error: unknown) {
      // 取消是调用方自己发起的，不是服务出问题，得原样抛回去。
      if (isAbortError(error)) throw error;
      const fallback = fallbackError();
      recordLastApiError({
        code: fallback.code,
        status: null,
        method: reqMethod,
        url: reqUrl,
      });
      throw new ArchiveApiError(fallback);
    }
  };
  const client = createClient<paths>({
    baseUrl: options.baseUrl ?? "",
    fetch: fetchImpl,
  });

  const getJob = async (jobId: string, accountId: string): Promise<Job> =>
    unwrap(
      await client.GET("/api/v1/jobs/{job_id}", {
        params: { path: { job_id: jobId }, query: { account_id: accountId } },
        headers: requestHeaders(),
      }),
    );

  const controlJob = async (
    action: "pause" | "resume" | "cancel",
    jobId: string,
    accountId: string,
  ): Promise<Job> => {
    const params = { path: { job_id: jobId }, query: { account_id: accountId } };
    if (action === "pause") {
      return unwrap(
        await client.POST("/api/v1/jobs/{job_id}/pause", {
          params,
          headers: requestHeaders(),
        }),
      );
    }
    if (action === "resume") {
      return unwrap(
        await client.POST("/api/v1/jobs/{job_id}/resume", {
          params,
          headers: requestHeaders(),
        }),
      );
    }
    return unwrap(
      await client.POST("/api/v1/jobs/{job_id}/cancel", {
        params,
        headers: requestHeaders(),
      }),
    );
  };

  return {
    async getAgentAccess() {
      return unwrap(await client.GET("/api/v1/agent-access", { headers: requestHeaders() }));
    },
    async setAgentAccess(enabled) {
      return unwrap(await client.PUT("/api/v1/agent-access", {
        headers: requestHeaders(), body: { enabled },
      }));
    },
    async createAgentGrant(accountId, scope, operationId) {
      return unwrap(await client.POST("/api/v1/agent-access/grants", {
        headers: requestHeaders(),
        body: {
          account_id: accountId,
          scope: { ...scope, allow_favorites: scope.allow_favorites ?? false },
          operation_id: operationId,
        },
      }));
    },
    async updateAgentGrant(id, version, operationId, scope) {
      return unwrap(await client.PUT("/api/v1/agent-access/grants/{grant_id}", {
        params: { path: { grant_id: id } },
        headers: requestHeaders(),
        body: {
          version,
          operation_id: operationId,
          scope: scope === null ? null : { ...scope, allow_favorites: scope.allow_favorites ?? false },
        },
      }));
    },
    async issueAgentCredential(id, resetOperationId) {
      return unwrap(await client.POST("/api/v1/agent-access/grants/{grant_id}/credential", {
        params: { path: { grant_id: id } }, headers: requestHeaders(),
        ...(resetOperationId === undefined ? {} : { body: { operation_id: resetOperationId } }),
      }));
    },
    async getAgentConsent(id) {
      return unwrap(await client.GET("/api/v1/agent-access/oauth/{request_id}", {
        params: { path: { request_id: id } }, headers: requestHeaders(),
      }));
    },
    async completeAgentConsent(id, grantId) {
      return unwrap(await client.POST("/api/v1/agent-access/oauth/{request_id}", {
        params: { path: { request_id: id } }, headers: requestHeaders(), body: { grant_id: grantId },
      }));
    },
    async offerAgentLink(id, accountId) {
      return unwrap(await client.POST("/api/v1/agent-access/grants/{grant_id}/link", {
        params: { path: { grant_id: id } }, headers: requestHeaders(),
        body: { account_id: accountId },
      }));
    },
    async bindAgentLink(accountId, code, localGrantId, version) {
      if ((localGrantId === undefined) !== (version === undefined)) throw new Error("INCOMPLETE_GRANT_VERSION");
      return unwrap(await client.POST("/api/v1/agent-access/bind", {
        headers: requestHeaders(), body: { account_id: accountId, code,
          ...(localGrantId !== undefined && version !== undefined ? { local_grant_id: localGrantId, version } : {}) },
      }));
    },
    async retryAgentLink(id) {
      return unwrap(await client.POST("/api/v1/agent-access/grants/{grant_id}/sync", {
        params: { path: { grant_id: id } }, headers: requestHeaders(),
      }));
    },
    async discardAgentLinkEdit(id) {
      const result = await client.DELETE("/api/v1/agent-access/grants/{grant_id}/sync", {
        params: { path: { grant_id: id } }, headers: requestHeaders(),
      });
      if (!result.response.ok) unwrap(result);
    },
    async getAgentAdditions(ticket) {
      return unwrap(await client.GET("/api/v1/agent-access/additions/{ticket}", {
        params: { path: { ticket } }, headers: requestHeaders(),
      }));
    },
    async resolveAgentAdditions(ticket, allow) {
      return unwrap(await client.POST("/api/v1/agent-access/additions/{ticket}", {
        params: { path: { ticket } }, headers: requestHeaders(), body: { allow },
      }));
    },
    async createAgentSelectionHandoff(input) {
      return unwrap(await client.POST("/api/v1/agent-access/selections", {
        headers: requestHeaders(),
        body: input,
      }));
    },
    async bootstrap() {
      return unwrap(
        await client.GET("/api/v1/bootstrap", { headers: requestHeaders() }),
      );
    },
    async getCapabilities() {
      return unwrap(
        await client.GET("/api/v1/capabilities", { headers: requestHeaders() }),
      );
    },
    async openRemoteWeb() {
      return unwrap(await client.POST("/api/v1/remote/web/open", { headers: requestHeaders() }));
    },
    async getRemoteArchiveStatus() {
      return unwrap(
        await client.GET("/api/v1/remote/status", { headers: requestHeaders() }),
      );
    },
    async listRemoteArchiveAccounts() {
      return unwrap(
        await client.GET("/api/v1/remote/accounts", { headers: requestHeaders() }),
      );
    },
    async listRemoteConversations(options = {}) {
      const query: {
        cursor?: string;
        limit?: number;
        source_account_id?: string;
        q?: string;
        tag?: string;
      } = {};
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      if (options.q !== undefined && options.q !== "") query.q = options.q;
      if (options.tag !== undefined && options.tag !== null && options.tag.trim() !== "") {
        query.tag = options.tag.trim();
      }
      return unwrap(
        await client.GET("/api/v1/remote/conversations", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async getRemoteConversation(conversationId, options = {}) {
      const query: { source_account_id?: string } = {};
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      return unwrap(
        await client.GET("/api/v1/remote/conversations/{conversation_id}", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
        }),
      );
    },
    async listRemoteConversationMembers(conversationId, options = {}) {
      const query: { cursor?: string; limit?: number; source_account_id?: string } = {};
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      return unwrap(
        await client.GET("/api/v1/remote/conversations/{conversation_id}/members", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
        }),
      );
    },
    async listRemoteConversationMessages(conversationId, options = {}) {
      const query: { cursor?: string; limit?: number; source_account_id?: string } = {};
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      return unwrap(
        await client.GET("/api/v1/remote/conversations/{conversation_id}/messages", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        }),
      );
    },
    async getRemoteMessageWindow(conversationId, anchorMessageId, options = {}) {
      const query: {
        anchor_message_id: string;
        before?: number;
        after?: number;
        source_account_id?: string;
      } = { anchor_message_id: anchorMessageId };
      if (options.before !== undefined) query.before = options.before;
      if (options.after !== undefined) query.after = options.after;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      return unwrap(
        await client.GET("/api/v1/remote/conversations/{conversation_id}/messages/window", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        }),
      );
    },
    async getRemoteAttachmentUrl(blobId, mediaOptions = {}) {
      return unwrap(
        await client.GET("/api/v1/remote/attachments/{blob_id}/url", {
          params: { path: { blob_id: blobId } },
          headers: requestHeaders(),
          ...(mediaOptions.signal === undefined ? {} : { signal: mediaOptions.signal }),
        }),
      );
    },
    async getRemoteAttachmentThumbnailUrl(blobId, mediaOptions = {}) {
      return unwrap(
        await client.GET("/api/v1/remote/attachments/{blob_id}/thumbnail-url", {
          params: { path: { blob_id: blobId } },
          headers: requestHeaders(),
          ...(mediaOptions.signal === undefined ? {} : { signal: mediaOptions.signal }),
        }),
      );
    },
    async searchRemoteArchive(q, options = {}) {
      const query: {
        q?: string;
        limit?: number;
        source_account_id?: string;
        conversation_id?: string[];
        sender_id?: string[];
        type?: MessageType[];
        has_attachment?: boolean;
        date_from?: number;
        date_to?: number;
        cursor?: string;
      } = {};
      // 空串不发：那不是「没给」，那是给了一个不能用的值，服务端会 400。
      // 不给关键词只按日期或类型筛，是本机搜索页的正常用法。
      if (q !== null && q !== "") query.q = q;
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      if (options.conversationIds?.length) query.conversation_id = options.conversationIds;
      if (options.senderIds?.length) query.sender_id = options.senderIds;
      if (options.messageTypes !== undefined) query.type = options.messageTypes;
      if (options.hasAttachment !== undefined) query.has_attachment = options.hasAttachment;
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      if (options.cursor !== undefined) query.cursor = options.cursor;
      return unwrap(
        await observeSearchRequest("remote", () => client.GET("/api/v1/remote/search", {
          params: { query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        })),
      );
    },
    async remoteSemanticSearch(q, options = {}) {
      const query: {
        q: string;
        limit?: number;
        source_account_id?: string;
        conversation_id?: string[];
        date_from?: number;
        date_to?: number;
      } = { q };
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      if (options.conversationIds?.length) query.conversation_id = options.conversationIds;
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      return unwrap(
        await observeSearchRequest("remote", () =>
          client.GET("/api/v1/remote/semantic-search", {
            params: { query },
            headers: requestHeaders(),
            ...(options.signal === undefined ? {} : { signal: options.signal }),
          }),
        ),
      );
    },
    async localSemanticSearch(q, options = {}) {
      const query: {
        q: string;
        limit?: number;
        source_account_id?: string;
        conversation_id?: string[];
        date_from?: number;
        date_to?: number;
      } = { q };
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sourceAccountId !== undefined) {
        query.source_account_id = options.sourceAccountId;
      }
      if (options.conversationIds?.length) query.conversation_id = options.conversationIds;
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      return unwrap(
        await observeSearchRequest("local", () =>
          client.GET("/api/v1/semantic-search", {
            params: { query },
            headers: requestHeaders(),
            ...(options.signal === undefined ? {} : { signal: options.signal }),
          }),
        ),
      );
    },
    async completeBrowserSetup(bootstrapToken, password) {
      return unwrap(
        await client.POST("/api/v1/auth/bootstrap", {
          body: { bootstrap_token: bootstrapToken, password },
          headers: requestHeaders(),
        }),
      );
    },
    async browserSignIn(password, secondFactor) {
      // 空串与未填是同一件事，别把一个空的两步验证码当成一次真实提交。
      const trimmed = secondFactor?.trim() ?? "";
      const body: { password: string; second_factor?: string } = { password };
      if (trimmed !== "") body.second_factor = trimmed;
      return unwrap(
        await client.POST("/api/v1/auth/sign-in", {
          body,
          headers: requestHeaders(),
        }),
      );
    },
    async browserSignOut() {
      unwrap(
        await client.POST("/api/v1/auth/sign-out", { headers: requestHeaders() }),
      );
    },
    async beginTotpEnrollment(password) {
      return unwrap(
        await client.POST("/api/v1/auth/totp/enrollment", {
          body: { password },
          headers: requestHeaders(),
        }),
      );
    },
    async enableTotp(code) {
      return unwrap(
        await client.POST("/api/v1/auth/totp/enable", {
          body: { code },
          headers: requestHeaders(),
        }),
      );
    },
    async disableTotp(password, secondFactor) {
      unwrap(
        await client.POST("/api/v1/auth/totp/disable", {
          body: { password, second_factor: secondFactor },
          headers: requestHeaders(),
        }),
      );
    },
    async listBrowserSessions() {
      return unwrap(
        await client.GET("/api/v1/remote/sessions", { headers: requestHeaders() }),
      );
    },
    async recordBrowserClientInfo(info) {
      const result = await client.POST("/api/v1/auth/client-info", { body: info, headers: requestHeaders() });
      if (!result.response.ok) unwrap(result);
    },
    async revokeBrowserSession(sessionId) {
      unwrap(
        await client.POST("/api/v1/remote/sessions/{session_id}/revoke", {
          params: { path: { session_id: sessionId } },
          headers: requestHeaders(),
        }),
      );
    },
    async revokeAllBrowserSessions() {
      const result = unwrap(
        await client.POST("/api/v1/remote/sessions/revoke-all", {
          headers: requestHeaders(),
        }),
      );
      return result.revoked_sessions;
    },
    async getReauthState() {
      return unwrap(
        await client.GET("/api/v1/auth/reauth/state", { headers: requestHeaders() }),
      );
    },
    async createReauthChallenge(purpose) {
      return unwrap(
        await client.POST("/api/v1/auth/reauth/challenge", {
          body: { purpose },
          headers: requestHeaders(),
        }),
      );
    },
    async verifyReauth(challengeId, credential) {
      return unwrap(
        await client.POST("/api/v1/auth/reauth/verify", {
          body: { challenge_id: challengeId, credential },
          headers: requestHeaders(),
        }),
      );
    },
    async lockReauth() {
      return unwrap(
        await client.POST("/api/v1/auth/reauth/lock", { headers: requestHeaders() }),
      );
    },
    async unlockReauthWithPassword(password) {
      return unwrap(
        await client.POST("/api/v1/auth/reauth/password", {
          body: { password },
          headers: requestHeaders(),
        }),
      );
    },
    async dismissReauthNotice() {
      const result = await client.DELETE("/api/v1/auth/reauth/notice", {
        headers: requestHeaders(),
      });
      if (!result.response.ok) unwrap(result);
    },
    async putReauthPolicy(enabled, policyVersion) {
      return unwrap(
        await client.PUT("/api/v1/auth/reauth/policy", {
          body: { enabled, policy_version: policyVersion },
          headers: requestHeaders(),
        }),
      );
    },
    async listPasskeys() {
      return unwrap(
        await client.GET("/api/v1/auth/passkeys", { headers: requestHeaders() }),
      );
    },
    async beginPasskeyRegistration(password) {
      return unwrap(
        await client.POST("/api/v1/auth/passkeys/registration/options", {
          body: { password },
          headers: requestHeaders(),
        }),
      );
    },
    async finishPasskeyRegistration(challengeId, credential, label) {
      const trimmed = label?.trim() ?? "";
      return unwrap(
        await client.POST("/api/v1/auth/passkeys/registration/verify", {
          body: {
            challenge_id: challengeId,
            credential,
            label: trimmed === "" ? null : trimmed,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async deletePasskey(passkeyId) {
      const result = await client.DELETE("/api/v1/auth/passkeys/{passkey_id}", {
        params: { path: { passkey_id: passkeyId } },
        headers: requestHeaders(),
      });
      if (!result.response.ok) unwrap(result);
    },
    async listRemoteDevices() {
      return unwrap(
        await client.GET("/api/v1/remote/devices", { headers: requestHeaders() }),
      );
    },
    async revokeRemoteSyncDevice(deviceId) {
      unwrap(
        await client.POST("/api/v1/remote/devices/{device_id}/revoke", {
          params: { path: { device_id: deviceId } },
          headers: requestHeaders(),
        }),
      );
    },
    async getObjectStorageConfig() {
      return unwrap(
        await client.GET("/api/v1/remote/object-storage/config", {
          headers: requestHeaders(),
        }),
      );
    },
    async confirmBrowserManagement(password, secondFactor) {
      return unwrap(await client.POST("/api/v1/auth/management/verify", {
        body: { password, second_factor: secondFactor || null }, headers: requestHeaders(),
      }));
    },
    async useAttachmentStorageForBackup(input) {
      return unwrap(await client.POST("/api/v1/remote/backup/use-object-storage", {
        body: input, headers: requestHeaders(),
      }));
    },
    async updateBrowserBackupPolicy(input) {
      return unwrap(await client.PUT("/api/v1/remote/backup/config/policy", { body: input, headers: requestHeaders() }));
    },
    async disableBrowserBackup() {
      return unwrap(await client.POST("/api/v1/remote/backup/disable", { headers: requestHeaders() }));
    },
    async testObjectStorageConfig(input) {
      return unwrap(
        await client.POST("/api/v1/remote/object-storage/config/test", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async updateObjectStorageConfig(input) {
      return unwrap(
        await client.PUT("/api/v1/remote/object-storage/config", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async restoreObjectStorageGeneration(storageGeneration) {
      return unwrap(
        await client.POST("/api/v1/remote/object-storage/config/restore", {
          body: { storage_generation: storageGeneration },
          headers: requestHeaders(),
        }),
      );
    },
    async getBackupConfig() {
      return unwrap(
        await client.GET("/api/v1/remote/backup/config", { headers: requestHeaders() }),
      );
    },
    async testBackupConfig(input) {
      return unwrap(
        await client.POST("/api/v1/remote/backup/config/test", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async updateBackupConfig(input) {
      return unwrap(
        await client.PUT("/api/v1/remote/backup/config", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async listBackupRuns() {
      return unwrap(
        await client.GET("/api/v1/remote/backup/runs", { headers: requestHeaders() }),
      );
    },
    async getRemoteSemanticConfig() {
      return unwrap(
        await client.GET("/api/v1/remote/semantic/config", { headers: requestHeaders() }),
      );
    },
    async updateRemoteSemanticConfig(input) {
      return unwrap(
        await client.PUT("/api/v1/remote/semantic/config", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async testRemoteSemanticConfig(input) {
      return unwrap(
        await client.POST("/api/v1/remote/semantic/config/test", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async getRemoteSemanticStatus() {
      return unwrap(
        await client.GET("/api/v1/remote/semantic/status", { headers: requestHeaders() }),
      );
    },
    async rebuildRemoteSemanticIndex(input = { confirm: true, action: "rebuild" }) {
      return unwrap(
        await client.POST("/api/v1/remote/semantic/rebuild", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async getRemoteUpdateStatus() {
      return unwrap(
        await client.GET("/api/v1/remote/updates/status", { headers: requestHeaders() }),
      );
    },
    async updateRemoteUpdatePreferences(input) {
      return unwrap(
        await client.PUT("/api/v1/remote/updates/preferences", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async checkRemoteUpdates(trigger) {
      return unwrap(
        await client.POST("/api/v1/remote/updates/check", {
          ...(trigger === undefined ? {} : { body: { trigger } }),
          headers: requestHeaders(),
        }),
      );
    },
    async postponeRemoteUpdateReminder(version, until) {
      return unwrap(
        await client.POST("/api/v1/remote/updates/postpone", {
          body: { version, ...(until === undefined ? {} : { until }) },
          headers: requestHeaders(),
        }),
      );
    },
    async applyRemoteUpdate(input) {
      return unwrap(
        await client.POST("/api/v1/remote/updates/apply", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async rollbackRemoteUpdate(input) {
      return unwrap(
        await client.POST("/api/v1/remote/updates/rollback", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async getLocalSemanticConfig() {
      return unwrap(
        await client.GET("/api/v1/semantic/config", { headers: requestHeaders() }),
      );
    },
    async updateLocalSemanticConfig(input) {
      return unwrap(
        await client.PUT("/api/v1/semantic/config", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async testLocalSemanticConfig(input) {
      return unwrap(
        await client.POST("/api/v1/semantic/config/test", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async getLocalSemanticStatus(options = {}) {
      return unwrap(
        await client.GET("/api/v1/semantic/status", {
          params: {
            query: options.probeRemote ? { probe_remote: true } : {},
          },
          headers: requestHeaders(),
        }),
      );
    },
    async rebuildLocalSemanticIndex(input = { confirm: true, action: "rebuild" }) {
      return unwrap(
        await client.POST("/api/v1/semantic/rebuild", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async createShare(input) {
      return unwrap(
        await client.POST("/api/v1/remote/shares", { body: input, headers: requestHeaders() }),
      );
    },
    async uploadShareObject(token, attachmentId, content) {
      // 原始字节：openapi-fetch 会把 body 当 JSON 序列化，所以这一条自己发。
      // 浏览器按 Blob 自动带 Content-Length，两端都先按它判大小再读。
      const headers = new Headers(requestHeaders());
      headers.set("Content-Type", "application/octet-stream");
      const response = await fetchImpl(
        new Request(
          `${options.baseUrl ?? ""}/api/v1/remote/shares/${encodeURIComponent(token)}/objects/${encodeURIComponent(attachmentId)}`,
          { method: "PUT", headers, body: content },
        ),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
    },
    async finalizeShare(token) {
      return unwrap(
        await client.POST("/api/v1/remote/shares/{token}/finalize", {
          params: { path: { token } },
          headers: requestHeaders(),
        }),
      );
    },
    async listShares() {
      const page = unwrap(
        await client.GET("/api/v1/remote/shares", { headers: requestHeaders() }),
      );
      return page.items;
    },
    async extendShare(token) {
      return unwrap(
        await client.POST("/api/v1/remote/shares/{token}/extend", {
          params: { path: { token } },
          headers: requestHeaders(),
        }),
      );
    },
    async getPublicShare(token, options) {
      return unwrap(
        await client.GET("/api/v1/public/shares/{token}", {
          params: {
            path: { token },
            query: options?.countView === undefined ? {} : { count_view: options.countView },
          },
        }),
      );
    },
    async deleteShare(token) {
      unwrap(
        await client.DELETE("/api/v1/remote/shares/{token}", {
          params: { path: { token } },
          headers: requestHeaders(),
        }),
      );
    },
    async requestBackupRun() {
      return unwrap(
        await client.POST("/api/v1/remote/backup/run-now", { headers: requestHeaders() }),
      );
    },
    async getLatestBackup() {
      return unwrap(
        await client.GET("/api/v1/remote/backup/latest", { headers: requestHeaders() }),
      );
    },
    async probeSources() {
      return unwrap(
        await client.GET("/api/v1/sources/probe", { headers: requestHeaders() }),
      );
    },
    async openSourceDataAccessHelper(action) {
      return unwrap(
        await client.POST("/api/v1/sources/data-access/open", {
          headers: requestHeaders(),
          body: { action },
        }),
      );
    },
    async listSources() {
      return unwrap(
        await client.GET("/api/v1/sources", { headers: requestHeaders() }),
      );
    },
    async listSourceConversations(sourceId, query) {
      return unwrap(await client.GET("/api/v1/sources/{source_id}/conversations", {
        params: { path: { source_id: sourceId }, query },
        headers: requestHeaders(),
      }));
    },
    async listSourceKeys() {
      return unwrap(await client.GET("/api/v1/sources/keys", { headers: requestHeaders() }));
    },
    async saveManualMessageKey(sourceId, key) {
      const result = await client.PUT("/api/v1/sources/{source_id}/keys/message", {
        params: { path: { source_id: sourceId } }, headers: requestHeaders(), body: { message_key: key },
      });
      if (!result.response.ok) unwrap(result);
    },
    async saveManualImageKey(sourceId, aes, xor) {
      const result = await client.PUT("/api/v1/sources/{source_id}/keys/image", {
        params: { path: { source_id: sourceId } }, headers: requestHeaders(), body: { aes, xor },
      });
      if (!result.response.ok) unwrap(result);
    },
    async displaySourceKey(sourceId, kind, token, signal) {
      return unwrap(await client.POST("/api/v1/sources/{source_id}/keys/display", {
        params: { path: { source_id: sourceId }, header: { "X-Liaoji-Key-Window": token } },
        headers: requestHeaders(), body: { kind }, signal, cache: "no-store",
      }));
    },
    async acquireKey(sourceId, method, userConsent) {
      unwrap(
        await client.POST("/api/v1/sources/{source_id}/key-acquisition", {
          params: { path: { source_id: sourceId } },
          body: { method, user_consent: userConsent },
          headers: requestHeaders(),
        }),
      );
    },
    async getKeyAcquisitionStatus() {
      return unwrap(
        await client.GET("/api/v1/sources/key-acquisition/status", {
          headers: requestHeaders(),
          cache: "no-store",
        }),
      );
    },
    async deleteKey(sourceId) {
      const result = await client.DELETE("/api/v1/sources/{source_id}/key", {
        params: { path: { source_id: sourceId } },
        headers: requestHeaders(),
      });
      if (!result.response.ok) unwrap(result);
    },
    async getLocalRefresh(accountId, conversationId) {
      return unwrap(await client.GET("/api/v1/local-refresh", { params: { query: { account_id: accountId, ...(conversationId == null ? {} : { conversation_id: conversationId }) } }, headers: requestHeaders() }));
    },
    async requestLocalRefresh(accountId, conversationId, automatic) {
      return unwrap(await client.POST("/api/v1/local-refresh", { body: { account_id: accountId, conversation_id: conversationId, automatic }, headers: requestHeaders() }));
    },
    async setLocalRefreshEnabled(enabled) {
      return unwrap(await client.PUT("/api/v1/local-refresh/settings", { body: { enabled }, headers: requestHeaders() }));
    },
    async createImport(accountId, importOptions = {}) {
      const created = unwrap(
        await client.POST("/api/v1/imports", {
          body: {
            account_id: accountId,
            conversation_ids: importOptions.conversation_ids ?? [],
            date_from: importOptions.date_from ?? null,
            date_to: importOptions.date_to ?? null,
            // 发现默认开、解码默认关（PSU-2.88）；与后端契约的 default 一致。
            discover_attachments: importOptions.discover_attachments ?? true,
            decode_media: importOptions.decode_media ?? false,
            // PSU-2.88 起默认关；与后端契约的 default 保持一致。
            build_search_index: importOptions.build_search_index ?? false,
            full_rescan: importOptions.full_rescan ?? false,
            ...(importOptions.initial_archive ? { initial_archive: true } : {}),
          },
          headers: requestHeaders(),
        }),
      );
      return created.job_id;
    },
    async retryImport(jobId, accountId) {
      const created = unwrap(await client.POST("/api/v1/imports/{job_id}/retry", {
        params: { path: { job_id: jobId }, query: { account_id: accountId } },
        headers: requestHeaders(),
      }));
      return created.job_id;
    },
    async listJobs(accountId) {
      const page = unwrap(
        await client.GET("/api/v1/jobs", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
      return page.items;
    },
    async listConversations(accountId, options = {}) {
      const query: { account_id: string; q?: string; tag?: string; cursor?: string; limit?: number } = {
        account_id: accountId,
      };
      if (options.q !== undefined && options.q !== "") query.q = options.q;
      if (options.tag !== undefined && options.tag !== null && options.tag.trim() !== "") {
        query.tag = options.tag.trim();
      }
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      return unwrap(
        await client.GET("/api/v1/conversations", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async getConversation(conversationId, accountId): Promise<ConversationDetail> {
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}", {
          params: {
            path: { conversation_id: conversationId },
            query: { account_id: accountId },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async excludeConversation(conversationId, accountId): Promise<ConversationExclusionResult> {
      return unwrap(
        await client.POST("/api/v1/conversations/{conversation_id}/exclude", {
          params: {
            path: { conversation_id: conversationId },
            query: { account_id: accountId },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async restoreConversation(conversationId, accountId): Promise<ConversationExclusionResult> {
      return unwrap(
        await client.DELETE("/api/v1/conversations/{conversation_id}/exclude", {
          params: {
            path: { conversation_id: conversationId },
            query: { account_id: accountId },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async listConversationMembers(conversationId, accountId, options = {}) {
      const query: { account_id: string; cursor?: string; limit?: number } = {
        account_id: accountId,
      };
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/members", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
        }),
      );
    },
    async getContact(contactId, accountId) {
      return unwrap(
        await client.GET("/api/v1/contacts/{contact_id}", {
          params: { path: { contact_id: contactId }, query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async listConversationMessages(conversationId, accountId, options = {}) {
      const query: { account_id: string; cursor?: string; limit?: number } = {
        account_id: accountId,
      };
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/messages", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        }),
      );
    },
    async getMessageWindow(conversationId, accountId, anchorMessageId, options = {}) {
      const query: {
        account_id: string;
        anchor_message_id: string;
        before?: number;
        after?: number;
      } = { account_id: accountId, anchor_message_id: anchorMessageId };
      if (options.before !== undefined) query.before = options.before;
      if (options.after !== undefined) query.after = options.after;
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/messages/window", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        }),
      );
    },
    async searchInConversation(conversationId, accountId, q, options = {}) {
      const query: {
        account_id: string;
        q?: string;
        sender_id?: string;
        type?: MessageType[];
        has_attachment?: boolean;
        date_from?: number;
        date_to?: number;
        cursor?: string;
        limit?: number;
      } = { account_id: accountId };
      if (q !== "") query.q = q;
      if (options.senderId !== undefined) query.sender_id = options.senderId;
      if (options.messageTypes !== undefined) query.type = options.messageTypes;
      if (options.hasAttachment !== undefined) query.has_attachment = options.hasAttachment;
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/search", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        }),
      );
    },
    async getConversationMessageDays(conversationId, accountId, options = {}) {
      const query: {
        account_id: string;
        date_from?: number;
        date_to?: number;
        utc_offset_minutes?: number;
      } = { account_id: accountId };
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      if (options.utcOffsetMinutes !== undefined) {
        query.utc_offset_minutes = options.utcOffsetMinutes;
      }
      const page = unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/message-days", {
          params: { path: { conversation_id: conversationId }, query },
          headers: requestHeaders(),
        }),
      );
      return page.items;
    },
    async retryAttachment(attachmentId, accountId, mediaOptions = {}) {
      return unwrap(
        await client.POST("/api/v1/attachments/{attachment_id}/retry", {
          params: { path: { attachment_id: attachmentId }, query: { account_id: accountId } },
          headers: requestHeaders(),
          ...(mediaOptions.signal === undefined ? {} : { signal: mediaOptions.signal }),
        }),
      );
    },
    async getAttachmentContent(attachmentId, accountId, contentOptions) {
      const query = new URLSearchParams({ account_id: accountId });
      if (contentOptions?.audioFormat !== undefined) {
        query.set("audio_format", contentOptions.audioFormat);
      }
      const response = await fetchImpl(
        new Request(
          `${options.baseUrl ?? ""}/api/v1/attachments/${encodeURIComponent(attachmentId)}/content?${query}`,
          { headers: requestHeaders(), ...(contentOptions?.signal === undefined ? {} : { signal: contentOptions.signal }) },
        ),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      return response.blob();
    },
    async getAttachmentThumbnail(attachmentId, accountId, mediaOptions = {}) {
      const query = new URLSearchParams({ account_id: accountId });
      const response = await fetchImpl(
        new Request(
          `${options.baseUrl ?? ""}/api/v1/attachments/${encodeURIComponent(attachmentId)}/thumbnail?${query}`,
          { headers: requestHeaders(), ...(mediaOptions.signal === undefined ? {} : { signal: mediaOptions.signal }) },
        ),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      return response.blob();
    },
    async searchMessages(accountId, q, options = {}) {
      const query: {
        account_id: string;
        q: string;
        conversation_id?: string[];
        sender_id?: string[];
        type?: MessageType[];
        has_attachment?: boolean;
        date_from?: number;
        date_to?: number;
        cursor?: string;
        limit?: number;
        sort?: SearchSort;
        file_class?: FileClass[];
      } = { account_id: accountId, q };
      // 空数组不发：那不是「没给」，那是「一个都不选」，会被当成没筛。
      if (options.conversationIds?.length) query.conversation_id = options.conversationIds;
      if (options.senderIds?.length) query.sender_id = options.senderIds;
      if (options.messageTypes !== undefined) query.type = options.messageTypes;
      if (options.hasAttachment !== undefined) query.has_attachment = options.hasAttachment;
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      if (options.sort !== undefined) query.sort = options.sort;
      if (options.fileClasses?.length) query.file_class = options.fileClasses;
      return unwrap(
        await observeSearchRequest("local", () => client.GET("/api/v1/search", {
          params: { query },
          headers: requestHeaders(),
          ...(options.signal === undefined ? {} : { signal: options.signal }),
        })),
      );
    },
    async listContacts(accountId, options = {}) {
      const query: { account_id: string; q?: string; cursor?: string; limit?: number } = {
        account_id: accountId,
      };
      if (options.q !== undefined && options.q !== "") query.q = options.q;
      if (options.cursor !== undefined) query.cursor = options.cursor;
      if (options.limit !== undefined) query.limit = options.limit;
      return unwrap(
        await client.GET("/api/v1/contacts", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async estimateExport(scope) {
      return unwrap(
        await client.POST("/api/v1/exports/estimate", {
          body: scope,
          headers: requestHeaders(),
        }),
      );
    },
    async createExport(scope, format) {
      return unwrap(
        await client.POST("/api/v1/exports", {
          body: { scope, format },
          headers: requestHeaders(),
        }),
      );
    },
    async listExports(accountId) {
      const page = unwrap(
        await client.GET("/api/v1/exports", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
      return page.items;
    },
    async getExport(exportId, accountId) {
      return unwrap(
        await client.GET("/api/v1/exports/{export_id}", {
          params: { path: { export_id: exportId }, query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async deleteExport(exportId, accountId) {
      return unwrap(await client.DELETE("/api/v1/exports/{export_id}", {
        params: {path:{export_id:exportId},query:{account_id:accountId}},
        headers:requestHeaders(),
      }));
    },
    async getAnalysis(accountId, options) {
      return unwrap(
        await client.GET("/api/v1/stats/analysis", {
          params: { query: {
            account_id: accountId, date_from: options.dateFrom, date_to: options.dateTo,
            ...(options.conversationKind === undefined ? {} : { conversation_kind: options.conversationKind }),
            ...(options.conversationId === undefined ? {} : { conversation_id: options.conversationId }),
          } },
          headers: requestHeaders(),
        }),
      );
    },
    async previewExport(scope, page) {
      return unwrap(await client.POST("/api/v1/exports/preview", {
        body: scope, headers: requestHeaders(), ...(page ? { params: { query: page } } : {}),
      }));
    },
    async getExportReport(exportId, accountId) {
      return unwrap(await client.GET("/api/v1/exports/{export_id}/report", { params: { path: { export_id: exportId }, query: { account_id: accountId } }, headers: requestHeaders() }));
    },
    async downloadExport(exportId, accountId) {
      return unwrap(await client.GET("/api/v1/exports/{export_id}/download", { params: { path: { export_id: exportId }, query: { account_id: accountId } }, headers: requestHeaders(), parseAs: "blob" }));
    },
    async openExportFolder(exportId, accountId) {
      const result = await client.POST("/api/v1/exports/{export_id}/open-folder", { params: { path: { export_id: exportId }, query: { account_id: accountId } }, headers: requestHeaders() });
      if (!result.response.ok || result.error !== undefined) unwrap(result);
    },
    async getDailyStats(accountId, options = {}) {
      const query: { account_id: string; date_from?: number; date_to?: number } = {
        account_id: accountId,
      };
      if (options.dateFrom !== undefined) query.date_from = options.dateFrom;
      if (options.dateTo !== undefined) query.date_to = options.dateTo;
      return unwrap(
        await client.GET("/api/v1/stats/daily", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async getConversationStats(accountId, limit) {
      const query: { account_id: string; limit?: number } = { account_id: accountId };
      if (limit !== undefined) query.limit = limit;
      return unwrap(
        await client.GET("/api/v1/stats/conversations", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async getCacheStatus(accountId) {
      return unwrap(
        await client.GET("/api/v1/cache/status", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async previewCacheCleanup(accountId, category) {
      return unwrap(
        await client.POST("/api/v1/cache/cleanup/preview", {
          body: { account_id: accountId, category, confirm: false },
          headers: requestHeaders(),
        }),
      );
    },
    async cleanupCache(accountId, category) {
      return unwrap(
        await client.POST("/api/v1/cache/cleanup", {
          body: { account_id: accountId, category, confirm: true },
          headers: requestHeaders(),
        }),
      );
    },
    async getSearchIndexState(accountId) {
      return unwrap(
        await client.GET("/api/v1/search/index", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async initializeSearchIndex(accountId) {
      return unwrap(
        await client.POST("/api/v1/search/index", {
          body: { account_id: accountId },
          headers: requestHeaders(),
        }),
      );
    },
    async deleteSearchIndex(accountId) {
      return unwrap(
        await client.DELETE("/api/v1/search/index", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async getAppSettings() {
      return unwrap(
        await client.GET("/api/v1/settings", { headers: requestHeaders() }),
      );
    },
    async updateAppSettings(mediaCacheQuotaBytes, autoUpdateEnabled, stickerFetchEnabled) {
      return unwrap(
        await client.PUT("/api/v1/settings", {
          body: {
            media_cache_quota_bytes: mediaCacheQuotaBytes,
            auto_update_enabled: autoUpdateEnabled,
            sticker_fetch_enabled: stickerFetchEnabled,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async getAutoSync() {
      return unwrap(
        await client.GET("/api/v1/auto-sync", { headers: requestHeaders() }),
      );
    },
    async getTranscriptionCredentials() {
      return unwrap(
        await client.GET("/api/v1/transcription/credentials", {
          headers: requestHeaders(),
        }),
      );
    },
    async putTranscriptionCredentials(input) {
      return unwrap(
        await client.PUT("/api/v1/transcription/credentials", {
          body: { secret_id: input.secretId, secret_key: input.secretKey },
          headers: requestHeaders(),
        }),
      );
    },
    async deleteTranscriptionCredentials() {
      return unwrap(
        await client.DELETE("/api/v1/transcription/credentials", {
          headers: requestHeaders(),
        }),
      );
    },
    async updateTranscriptionSettings(input) {
      return unwrap(
        await client.PUT("/api/v1/transcription", {
          body: {
            transcription_enabled: input.enabled,
            transcription_auto_new: input.autoNew,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async updateAutoSync(input) {
      return unwrap(
        await client.PUT("/api/v1/auto-sync", {
          body: {
            enabled: input.enabled,
            interval_minutes: input.intervalMinutes,
            include_originals: input.includeOriginals,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async getAutostartStatus() {
      return unwrap(
        await client.GET("/api/v1/autostart", { headers: requestHeaders() }),
      );
    },
    async updateAutostart(input) {
      return unwrap(
        await client.PUT("/api/v1/autostart", {
          body: {
            enabled: input.enabled,
            start_hidden: input.startHidden,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async openAutostartSystemSettings() {
      return unwrap(
        await client.POST("/api/v1/autostart/open-settings", {
          headers: requestHeaders(),
        }),
      );
    },
    async getUninstallPreview() {
      return unwrap(
        await client.GET("/api/v1/uninstall/preview", { headers: requestHeaders() }),
      );
    },
    async startUninstall(input) {
      return unwrap(
        await client.POST("/api/v1/uninstall", {
          body: {
            mode: input.mode,
            confirm: input.confirm,
            confirmation_phrase: input.confirmationPhrase ?? null,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async openUninstallDataDir() {
      return unwrap(
        await client.POST("/api/v1/uninstall/open-data-dir", {
          headers: requestHeaders(),
        }),
      );
    },
    async getUpdateStatus() {
      return unwrap(
        await client.GET("/api/v1/updates/status", { headers: requestHeaders() }),
      );
    },
    async markLaunchHealthy() {
      return unwrap(await client.POST("/api/v1/updates/launch-healthy", {
        headers: requestHeaders(),
      }));
    },
    async setUpdateChannel(channel) {
      return unwrap(await client.POST("/api/v1/updates/channel", {
        body: { channel }, headers: requestHeaders(),
      }));
    },
    async checkForUpdates(trigger) {
      return unwrap(
        await client.POST("/api/v1/updates/check", {
          ...(trigger === undefined ? {} : { body: { trigger } }),
          headers: requestHeaders(),
        }),
      );
    },
    async postponeUpdateReminder(version, until) {
      return unwrap(
        await client.POST("/api/v1/updates/postpone", {
          body: { version, ...(until === undefined ? {} : { until }) },
          headers: requestHeaders(),
        }),
      );
    },
    async applyUpdate(version) {
      return unwrap(
        await client.POST("/api/v1/updates/apply", {
          body: { version, confirm: true },
          headers: requestHeaders(),
        }),
      );
    },
    async installUpdateNow(version) {
      return unwrap(
        await client.POST("/api/v1/updates/install-now", {
          body: { version, confirm: true },
          headers: requestHeaders(),
        }),
      );
    },
    async rollbackUpdate() {
      return unwrap(
        await client.POST("/api/v1/updates/rollback", {
          body: { confirm: true },
          headers: requestHeaders(),
        }),
      );
    },
    async getSyncHealth(accountId) {
      return unwrap(
        await client.GET("/api/v1/sync/health", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async getFailedAttachmentUploads(accountId, options) {
      const query: {
        account_id: string;
        error_code?: string;
        limit?: number;
      } = { account_id: accountId };
      if (options?.errorCode !== undefined && options.errorCode !== null && options.errorCode.trim() !== "") {
        query.error_code = options.errorCode.trim();
      }
      if (options?.limit !== undefined) {
        query.limit = options.limit;
      }
      return unwrap(
        await client.GET("/api/v1/sync/failed-attachments", {
          params: { query },
          headers: requestHeaders(),
        }),
      );
    },
    async runSync(accountId) {
      return unwrap(
        await client.POST("/api/v1/sync/run", {
          body: { account_id: accountId },
          headers: requestHeaders(),
        }),
      );
    },
    async createSyncJob(input) {
      return unwrap(
        await client.POST("/api/v1/sync/jobs", {
          body: {
            account_id: input.accountId,
            include_originals: input.includeOriginals,
            allow_low_space: input.allowLowSpace ?? false,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async getWechatCleanupReadiness(conversationId, accountId, keepMonths) {
      return unwrap(
        await client.GET("/api/v1/conversations/{conversation_id}/wechat-cleanup", {
          params: {
            path: { conversation_id: conversationId },
            query: { account_id: accountId, keep_months: keepMonths },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async startWechatCleanupSync(conversationId, accountId, keepMonths) {
      return unwrap(
        await client.POST("/api/v1/conversations/{conversation_id}/wechat-cleanup/sync", {
          params: {
            path: { conversation_id: conversationId },
            query: { account_id: accountId, keep_months: keepMonths },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async issuePairingCode() {
      return unwrap(
        await client.POST("/api/v1/remote/pairing-codes", {
          headers: requestHeaders(),
        }),
      );
    },
    async redeemPairingCode(input) {
      return unwrap(
        await client.POST("/api/v1/remote/pairing", {
          body: {
            base_url: input.baseUrl,
            pairing_code: input.pairingCode,
            device_name: input.deviceName,
          },
          headers: requestHeaders(),
        }),
      );
    },
    sameOriginFetch,
    async submitFeedback(input) {
      // 薄封装：契约怎么写就怎么发。这里**不加字段也不改字段**——`project_id`
      // 由后端注入，`context` 由调用方拼好，本层不替谁做主。
      return unwrap(
        await client.POST("/api/v1/feedback", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async getDiagnosticsSummary() {
      return unwrap(
        await client.GET("/api/v1/diagnostics/summary", {
          headers: requestHeaders(),
        }),
      );
    },
    async getDiagAssistantStatus() {
      return unwrap(
        await client.GET("/api/v1/diagnostics/assistant/status", {
          headers: requestHeaders(),
        }),
      );
    },
    async updateDiagAssistantSettings(input) {
      return unwrap(
        await client.PUT("/api/v1/diagnostics/assistant/settings", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async runDiagAssistantPreflight(input = { symptom: "", refresh_kb: true }) {
      return unwrap(
        await client.POST("/api/v1/diagnostics/assistant/preflight", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async runDiagAssistantDiagnose(input) {
      return unwrap(
        await client.POST("/api/v1/diagnostics/assistant/diagnose", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async streamDiagAssistantDiagnose(input, signal) {
      const base = (options.baseUrl ?? "").replace(/\/+$/, "");
      return sameOriginFetch(`${base}/api/v1/diagnostics/assistant/diagnose/stream`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(input),
        ...(signal === undefined ? {} : { signal }),
      });
    },
    async resolveDiagAssistantScriptApproval(input) {
      return unwrap(
        await client.POST("/api/v1/diagnostics/assistant/approve-script", {
          body: input,
          headers: requestHeaders(),
        }),
      );
    },
    async streamDiagAssistantScriptApproval(input, signal) {
      const base = (options.baseUrl ?? "").replace(/\/+$/, "");
      return sameOriginFetch(`${base}/api/v1/diagnostics/assistant/approve-script/stream`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(input),
        ...(signal === undefined ? {} : { signal }),
      });
    },
    async checkDiagAssistantPlugin() {
      return unwrap(
        await client.POST("/api/v1/diagnostics/assistant/plugin/check", {
          headers: requestHeaders(),
        }),
      );
    },
    async installDiagAssistantPlugin() {
      return unwrap(
        await client.POST("/api/v1/diagnostics/assistant/plugin/install", {
          headers: requestHeaders(),
        }),
      );
    },
    async listFavorites(accountId, favoriteOptions = {}) {
      const query: {
        account_id: string;
        category?: FavoriteCategory;
        cache_state?: FavoriteCacheState;
        q?: string;
        tag?: string;
        cursor?: string;
        limit?: number;
      } = { account_id: accountId };
      if (favoriteOptions.category !== undefined && favoriteOptions.category !== null) {
        query.category = favoriteOptions.category;
      }
      if (favoriteOptions.cacheState !== undefined && favoriteOptions.cacheState !== null) {
        query.cache_state = favoriteOptions.cacheState;
      }
      if (favoriteOptions.q !== undefined && favoriteOptions.q.trim() !== "") {
        query.q = favoriteOptions.q.trim();
      }
      if (favoriteOptions.tag !== undefined && favoriteOptions.tag !== null && favoriteOptions.tag.trim() !== "") {
        query.tag = favoriteOptions.tag.trim();
      }
      if (favoriteOptions.cursor !== undefined && favoriteOptions.cursor !== "") {
        query.cursor = favoriteOptions.cursor;
      }
      if (favoriteOptions.limit !== undefined) {
        query.limit = favoriteOptions.limit;
      }
      return unwrap(
        await client.GET("/api/v1/favorites", {
          params: { query },
          headers: requestHeaders(),
          ...(favoriteOptions.signal === undefined ? {} : { signal: favoriteOptions.signal }),
        }),
      );
    },
    async refreshFavorites(accountId) {
      return unwrap(
        await client.POST("/api/v1/favorites/refresh", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async getFavoritesPreloadSummary(accountId, summaryOptions = {}) {
      return unwrap(
        await client.GET("/api/v1/favorites/preload/summary", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
          ...(summaryOptions.signal === undefined ? {} : { signal: summaryOptions.signal }),
        }),
      );
    },
    async backfillFavoritesFromChat(accountId) {
      return unwrap(
        await client.POST("/api/v1/favorites/preload/backfill", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async getFavoritesPreloadSession(sessionOptions = {}) {
      return unwrap(
        await client.GET("/api/v1/favorites/preload/session", {
          headers: requestHeaders(),
          ...(sessionOptions.signal === undefined ? {} : { signal: sessionOptions.signal }),
        }),
      );
    },
    async startFavoritesPreload(input) {
      return unwrap(
        await client.POST("/api/v1/favorites/preload/start", {
          body: {
            account_id: input.accountId,
            mode: input.mode,
          },
          headers: requestHeaders(),
        }),
      );
    },
    async pauseFavoritesPreload() {
      return unwrap(
        await client.POST("/api/v1/favorites/preload/pause", {
          headers: requestHeaders(),
        }),
      );
    },
    async resumeFavoritesPreload() {
      return unwrap(
        await client.POST("/api/v1/favorites/preload/resume", {
          headers: requestHeaders(),
        }),
      );
    },
    async stopFavoritesPreload() {
      return unwrap(
        await client.POST("/api/v1/favorites/preload/stop", {
          headers: requestHeaders(),
        }),
      );
    },
    async getFavorite(favoriteId, accountId, detailOptions = {}) {
      return unwrap(
        await client.GET("/api/v1/favorites/{favorite_id}", {
          params: {
            path: { favorite_id: favoriteId },
            query: { account_id: accountId },
          },
          headers: requestHeaders(),
          ...(detailOptions.signal === undefined ? {} : { signal: detailOptions.signal }),
        }),
      );
    },
    async getFavoriteAttachment(favoriteId, attachmentId, accountId, mediaOptions = {}) {
      const query = new URLSearchParams({ account_id: accountId });
      if (mediaOptions.variant !== undefined) {
        query.set("variant", mediaOptions.variant);
      }
      const response = await fetchImpl(
        new Request(
          `${options.baseUrl ?? ""}/api/v1/favorites/${encodeURIComponent(favoriteId)}/attachments/${encodeURIComponent(attachmentId)}?${query}`,
          {
            headers: requestHeaders(),
            ...(mediaOptions.signal === undefined ? {} : { signal: mediaOptions.signal }),
          },
        ),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      return response.blob();
    },
    async fetchFavoriteArticleSnapshot(favoriteId, accountId) {
      return unwrap(
        await client.POST("/api/v1/favorites/{favorite_id}/article-snapshot", {
          params: {
            path: { favorite_id: favoriteId },
            query: { account_id: accountId },
          },
          headers: requestHeaders(),
        }),
      );
    },
    async exportFavoritesMarkdown(accountId, input) {
      const headers = new Headers(requestHeaders());
      headers.set("Content-Type", "application/json");
      const query = new URLSearchParams({ account_id: accountId });
      const response = await fetchImpl(
        new Request(`${options.baseUrl ?? ""}/api/v1/favorites/export-markdown?${query}`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            favorite_ids: input.favoriteIds,
            include_media: input.includeMedia ?? true,
          }),
        }),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      const mediaType = response.headers.get("Content-Type") ?? "application/octet-stream";
      const disposition = response.headers.get("Content-Disposition") ?? "";
      const utf8Match = /filename\*=UTF-8''([^;\r\n]+)/i.exec(disposition);
      const quotedMatch = /filename="([^"]+)"/i.exec(disposition);
      let filename = mediaType.includes("zip") ? "wechat-favorites.zip" : "wechat-favorite.md";
      if (utf8Match?.[1] !== undefined) {
        try {
          filename = decodeURIComponent(utf8Match[1]);
        } catch {
          filename = utf8Match[1];
        }
      } else if (quotedMatch?.[1] !== undefined) {
        filename = quotedMatch[1];
      }
      return {
        blob: await response.blob(),
        filename,
        mediaType,
      };
    },
    async searchLocalFavoritesSemantic(accountId, q, semOptions = {}) {
      const query: {
        account_id: string;
        q: string;
        category?: FavoriteCategory;
        limit?: number;
      } = { account_id: accountId, q };
      if (semOptions.category !== undefined && semOptions.category !== null) {
        query.category = semOptions.category;
      }
      if (semOptions.limit !== undefined) {
        query.limit = semOptions.limit;
      }
      return unwrap(
        await client.GET("/api/v1/favorites/search/semantic", {
          params: { query },
          headers: requestHeaders(),
          ...(semOptions.signal === undefined ? {} : { signal: semOptions.signal }),
        }),
      );
    },
    async listRemoteFavorites(favoriteOptions = {}) {
      const query: {
        source_account_id?: string;
        category?: FavoriteCategory;
        q?: string;
        tag?: string;
        cursor?: string;
        limit?: number;
      } = {};
      if (favoriteOptions.sourceAccountId !== undefined && favoriteOptions.sourceAccountId !== null && favoriteOptions.sourceAccountId !== "") {
        query.source_account_id = favoriteOptions.sourceAccountId;
      }
      if (favoriteOptions.category !== undefined && favoriteOptions.category !== null) {
        query.category = favoriteOptions.category;
      }
      if (favoriteOptions.q !== undefined && favoriteOptions.q.trim() !== "") {
        query.q = favoriteOptions.q.trim();
      }
      if (favoriteOptions.tag !== undefined && favoriteOptions.tag !== null && favoriteOptions.tag.trim() !== "") {
        query.tag = favoriteOptions.tag.trim();
      }
      if (favoriteOptions.cursor !== undefined && favoriteOptions.cursor !== "") {
        query.cursor = favoriteOptions.cursor;
      }
      if (favoriteOptions.limit !== undefined) {
        query.limit = favoriteOptions.limit;
      }
      return unwrap(
        await client.GET("/api/v1/remote/favorites", {
          params: { query },
          headers: requestHeaders(),
          ...(favoriteOptions.signal === undefined ? {} : { signal: favoriteOptions.signal }),
        }),
      );
    },
    async getRemoteFavorite(favoriteId, detailOptions = {}) {
      const query: { source_account_id?: string } = {};
      if (detailOptions.sourceAccountId !== undefined && detailOptions.sourceAccountId !== null && detailOptions.sourceAccountId !== "") {
        query.source_account_id = detailOptions.sourceAccountId;
      }
      return unwrap(
        await client.GET("/api/v1/remote/favorites/{favorite_id}", {
          params: {
            path: { favorite_id: favoriteId },
            query,
          },
          headers: requestHeaders(),
          ...(detailOptions.signal === undefined ? {} : { signal: detailOptions.signal }),
        }),
      );
    },
    async exportRemoteFavoritesMarkdown(input) {
      const headers = new Headers(requestHeaders());
      headers.set("Content-Type", "application/json");
      const query = new URLSearchParams();
      if (input.sourceAccountId !== undefined && input.sourceAccountId !== null && input.sourceAccountId !== "") {
        query.set("source_account_id", input.sourceAccountId);
      }
      const suffix = query.toString() === "" ? "" : `?${query.toString()}`;
      const response = await fetchImpl(
        new Request(`${options.baseUrl ?? ""}/api/v1/remote/favorites/export-markdown${suffix}`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            favorite_ids: input.favoriteIds,
            include_media: input.includeMedia ?? true,
          }),
        }),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      const mediaType = response.headers.get("Content-Type") ?? "application/octet-stream";
      const disposition = response.headers.get("Content-Disposition") ?? "";
      const utf8Match = /filename\*=UTF-8''([^;\r\n]+)/i.exec(disposition);
      const quotedMatch = /filename="([^"]+)"/i.exec(disposition);
      let filename = mediaType.includes("zip") ? "wechat-favorites.zip" : "wechat-favorite.md";
      if (utf8Match?.[1] !== undefined) {
        try {
          filename = decodeURIComponent(utf8Match[1]);
        } catch {
          filename = utf8Match[1];
        }
      } else if (quotedMatch?.[1] !== undefined) {
        filename = quotedMatch[1];
      }
      return {
        blob: await response.blob(),
        filename,
        mediaType,
      };
    },
    async searchRemoteFavoritesSemantic(q, semOptions = {}) {
      const query: {
        q: string;
        source_account_id?: string;
        category?: FavoriteCategory;
        limit?: number;
      } = { q };
      if (semOptions.sourceAccountId !== undefined && semOptions.sourceAccountId !== null && semOptions.sourceAccountId !== "") {
        query.source_account_id = semOptions.sourceAccountId;
      }
      if (semOptions.category !== undefined && semOptions.category !== null) {
        query.category = semOptions.category;
      }
      if (semOptions.limit !== undefined) {
        query.limit = semOptions.limit;
      }
      return unwrap(
        await client.GET("/api/v1/remote/favorites/search/semantic", {
          params: { query },
          headers: requestHeaders(),
          ...(semOptions.signal === undefined ? {} : { signal: semOptions.signal }),
        }),
      );
    },
    async getStorageOverview(accountId) {
      return unwrap(
        await client.GET("/api/v1/storage/overview", {
          params: { query: { account_id: accountId } },
          headers: requestHeaders(),
        }),
      );
    },
    async previewStorageReclaim(accountId) {
      return unwrap(
        await client.POST("/api/v1/storage/reclaim/preview", {
          // 预览忽略这个字段，但契约把它列成了必填的一部分；显式传 false 比让
          // 生成的类型宽松掉更安全——执行端点靠它挡住误触。
          body: { account_id: accountId, confirm: false },
          headers: requestHeaders(),
        }),
      );
    },
    async startStorageReclaim(accountId) {
      return unwrap(
        await client.POST("/api/v1/storage/reclaim", {
          body: { account_id: accountId, confirm: true },
          headers: requestHeaders(),
        }),
      );
    },
    async unloadMediaCache(accountId) {
      return unwrap(
        await client.POST("/api/v1/storage/unload", {
          body: {
            account_id: accountId,
            confirmation: "UNLOAD_LOCAL_MEDIA_CACHE",
          },
          headers: requestHeaders(),
        }),
      );
    },
    getJob,
    pauseJob: (jobId, accountId) => controlJob("pause", jobId, accountId),
    resumeJob: (jobId, accountId) => controlJob("resume", jobId, accountId),
    cancelJob: (jobId, accountId) => controlJob("cancel", jobId, accountId),
    async readJobEvents(jobId, accountId, onEvent, eventOptions = {}) {
      const query = new URLSearchParams({
        account_id: accountId,
        wait_ms: String(eventOptions.waitMs ?? 25_000),
      });
      const headers = new Headers(requestHeaders());
      headers.set("Accept", "text/event-stream");
      if (eventOptions.lastSequence !== undefined) {
        headers.set("Last-Event-ID", String(eventOptions.lastSequence));
      }
      const requestInit: RequestInit = { headers };
      if (eventOptions.signal !== undefined) {
        requestInit.signal = eventOptions.signal;
      }
      const response = await fetchImpl(
        new Request(
          `${options.baseUrl ?? ""}/api/v1/jobs/${encodeURIComponent(jobId)}/events?${query}`,
          requestInit,
        ),
      );
      if (!response.ok) {
        await throwResponseError(response);
      }
      if (response.body === null) {
        return eventOptions.lastSequence ?? 0;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let lastSequence = eventOptions.lastSequence ?? 0;
      for (;;) {
        const { done, value } = await reader.read();
        buffer += decoder.decode(value, { stream: !done }).replaceAll("\r\n", "\n");
        let boundary = buffer.indexOf("\n\n");
        while (boundary >= 0) {
          const frame = parseFrame(buffer.slice(0, boundary));
          buffer = buffer.slice(boundary + 2);
          if (frame !== null && frame.sequence > lastSequence) {
            lastSequence = frame.sequence;
            onEvent(frame);
          }
          boundary = buffer.indexOf("\n\n");
        }
        if (done) {
          break;
        }
      }
      return lastSequence;
    },
  };
};
