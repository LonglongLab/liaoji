<script setup lang="ts">
import { useQueryClient } from "@tanstack/vue-query";
import {
  BarChart2,
  Bookmark,
  Check,
  ChevronDown,
  Ellipsis,
  LayoutGrid,
  Link2,
  MessageCircle,
  MessageSquare,
  Pin,
  RefreshCw,
  Search,
  Settings,
  Upload,
  X,
} from "@lucide/vue";
import {
  computed,
  defineAsyncComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  toRef,
  watch,
} from "vue";
import { routerKey, useRoute, useRouter } from "vue-router";

import { archiveApiKey, useArchiveApi } from "@/api/injection";
import brandMark from "@/assets/brand/liaoji-mark.svg";
import AppAction from "@/components/ui/AppAction.vue";
import OpenRemoteWeb from "@/components/OpenRemoteWeb.vue";
import AvatarBadge from "@/components/AvatarBadge.vue";
import ImportProgressBanner from "@/components/ImportProgressBanner.vue";
import RemoteUpdateEntryPrompt from "@/components/RemoteUpdateEntryPrompt.vue";

// 仅本机桌面引导页点击时按需懒加载，避免拉入 AppShell 首屏包体积。
const OnboardingUpdateDialog = defineAsyncComponent(
  () => import("@/components/OnboardingUpdateDialog.vue"),
);
import SyncProgressBanner from "@/components/SyncProgressBanner.vue";
import UpdateEntryPrompt from "@/components/UpdateEntryPrompt.vue";
import NativeWindowControls from "@/components/NativeWindowControls.vue";
import { useAccountSwitcher } from "@/composables/useAccountSwitcher";
import { useModalFocus } from "@/composables/useModalFocus";
import {
  canOpenRemoteWeb,
  capabilityState,
  supportsRemoteUpdatePrompt,
  topbarEntry,
  visibleNavItems,
  workspaceShellMeta,
} from "@/lib/capabilities";
import { openDiagnosticFeedback } from "@/lib/diagnosticFeedback";
import { openPlatformFeedback } from "@/lib/platformFeedback";
import {
  createNativeTitlebarDragController,
  EMPTY_NATIVE_WINDOW_SNAPSHOT,
  type NativeWindowSnapshot,
  readNativeWindowSnapshot,
} from "@/lib/nativeWindowState";
import { SYNC_HEALTH_STALE_MS } from "@/lib/syncHealthSnapshot";
import { useCapabilityStore } from "@/stores/capabilities";

const props = withDefaults(defineProps<{
  variant: "onboarding" | "app";
  accountName: string | undefined;
  mode?: "local" | "remote";
}>(), {
  mode: "local",
});

const route = props.variant === "app" ? useRoute() : null;
const router = props.variant === "app" ? useRouter() : inject(routerKey, null);
const api = props.variant === "app" ? useArchiveApi() : inject(archiveApiKey, null);
const queryClient = props.variant === "app" ? useQueryClient() : null;
const shellMeta = computed(() => workspaceShellMeta(props.mode));
const accountSwitcherOpen = ref(false);
const supportsNativeControls = computed(
  () => props.variant === "onboarding" || shellMeta.value.supportsLocalChrome,
);
const windowSnapshot = ref<NativeWindowSnapshot>(
  supportsNativeControls.value ? readNativeWindowSnapshot() : EMPTY_NATIVE_WINDOW_SNAPSHOT,
);
const nativeWindowReady = computed(
  () => windowSnapshot.value.available && windowSnapshot.value.platform === "windows",
);
const macosChromeReady = computed(
  () => windowSnapshot.value.available && windowSnapshot.value.platform === "macos",
);
const macosFullscreen = computed(
  () => macosChromeReady.value && windowSnapshot.value.fullscreen,
);
const titlebarDragReady = computed(() => nativeWindowReady.value || macosChromeReady.value);
const onNativeChromeChange = (snapshot: NativeWindowSnapshot): void => {
  windowSnapshot.value = snapshot;
};
const onNativeWindowsReady = (ready: boolean): void => {
  if (ready && windowSnapshot.value.platform !== "macos") {
    windowSnapshot.value = {
      ...windowSnapshot.value,
      available: true,
      platform: "windows",
    };
  }
};
const nativeControls = ref<InstanceType<typeof NativeWindowControls> | null>(null);
const titlebarDrag = createNativeTitlebarDragController({
  isReady: () => titlebarDragReady.value,
  startDrag: () => {
    nativeControls.value?.startDrag();
  },
  toggleMaximize: () => {
    nativeControls.value?.toggleMaximize();
  },
});
const accountSwitcherTrigger = ref<HTMLElement | null>(null);
const accountSwitcherWrap = ref<HTMLElement | null>(null);

const closeAccountSwitcher = (restoreFocus = false): void => {
  accountSwitcherOpen.value = false;
  if (restoreFocus) {
    void nextTick(() => accountSwitcherTrigger.value?.focus());
  }
};

const switcher = useAccountSwitcher({
  enabled: props.variant === "app",
  workspace: props.mode,
  accountName: toRef(props, "accountName"),
  route,
  router,
  api,
  queryClient,
  onAfterSwitch: () => closeAccountSwitcher(true),
  onBeforeAdd: () => closeAccountSwitcher(false),
});

const switcherEntries = switcher.entries;
const switcherAvailable = switcher.available;
const workspaceAccountId = switcher.workspaceAccountId;
const accountLabel = switcher.accountLabel;
const accountAvatar = switcher.accountAvatar;
const switcherBusy = switcher.busy;
const pinnedAccountLost = switcher.pinnedAccountLost;
const pinnedEntry = switcher.pinnedEntry;
const pinningAvailable = switcher.pinningAvailable;
const togglePin = switcher.togglePin;
const onSelectEntry = switcher.selectEntry;
const addAccount = switcher.addAccount;

/**
 * 这一页自己排满整块工作区、自己管滚动吗？
 *
 * 判定从路由 `meta.canvas` 来，不再是这里写死的一串路径——PSU-2.66 把全局搜索
 * 改成三栏画布时就漏掉了它，于是那一页被套进 `.app-main` 的 36/44 留白里，
 * 范围栏没有像原型那样紧贴图标栏。加一页就得回来改一次的名单，迟早会漏。
 */
const isWorkspaceCanvas = computed(() => route?.meta.canvas === true);
const currentPath = computed(() => route?.path ?? "");

// 菜单、顶栏入口和工作区切换全部从集中清单派生（`@/lib/capabilities`）。
const capabilities = useCapabilityStore();

const navItems = computed(() =>
  visibleNavItems(capabilities.deployment, capabilities.states, props.mode),
);
const NAV_ICONS = {
  overview: LayoutGrid,
  conversations: MessageSquare,
  favorites: Bookmark,
  search: Search,
  export: Upload,
  shares: Link2,
  stats: BarChart2,
} as const;
/** H5 底部导航严格控制在 ≤ 5 项（方案 A，PSU-2.317）：超出 5 项时第 5 格收口为「更多」上滑抽屉。 */
const MOBILE_NAV_MAX = 5;
const hasMobileOverflow = computed(() => navItems.value.length > MOBILE_NAV_MAX);
const mobileOverflowItems = computed(() =>
  hasMobileOverflow.value ? navItems.value.slice(MOBILE_NAV_MAX - 1) : [],
);
const mobileOverflowIds = computed(
  () => new Set(mobileOverflowItems.value.map((item) => item.id)),
);
const mobileOverflowActive = computed(() =>
  mobileOverflowItems.value.some((item) => currentPath.value === item.to),
);
const mobileMoreOpen = ref(false);
const mobileMoreTrigger = ref<HTMLElement | null>(null);
const closeMobileMore = (restoreFocus = false): void => {
  if (!mobileMoreOpen.value) return;
  mobileMoreOpen.value = false;
  if (restoreFocus) {
    void nextTick(() => mobileMoreTrigger.value?.focus());
  }
};
const {
  container: mobileMoreSheet,
  initial: mobileMoreInitial,
  onKeydown: onMobileMoreKeydown,
} = useModalFocus(mobileMoreOpen, () => closeMobileMore(true));
void mobileMoreSheet;
void mobileMoreInitial;
watch(hasMobileOverflow, (overflow) => {
  if (!overflow) mobileMoreOpen.value = false;
});
// 顶栏两个位置也从清单派生：远程端的设置屏是另一条路由，写死 `/settings`
// 就会把它漏掉，而漏掉的入口在界面上看不出来。
const healthEntry = computed(() =>
  topbarEntry(capabilities.deployment, capabilities.states, props.mode, "health"),
);
const settingsEntry = computed(() =>
  topbarEntry(capabilities.deployment, capabilities.states, props.mode, "settings"),
);
const remoteUpdatePromptEnabled = computed(
  () =>
    props.mode === "remote" &&
    supportsRemoteUpdatePrompt(
      capabilities.deployment,
      capabilities.authState,
      capabilities.states,
    ),
);
const showsRemoteWebEntry = computed(() =>
  canOpenRemoteWeb(capabilities.deployment, capabilities.states),
);
/**
 * 提交反馈没有自己的目的地，它是别的屏上的一个按钮，所以不走 `topbarEntry`
 * ——那一套是给「有 surface 的能力」用的。远程端按归属表判 unsupported，
 * 入口在那一端永远不出现（那半个界面跑在别人的手机浏览器里，它既出不去，
 * 也不该替这台机器的用户发反馈）。这是声明过的 profile 差异，不是漏实现。
 */
const feedbackAvailable = computed(() => {
  if (api === null) return false;
  if (props.variant === "onboarding") {
    return (
      capabilities.deployment === "local" &&
      capabilityState(capabilities.deployment, capabilities.states, "feedback") !== "unsupported"
    );
  }
  return (
    capabilityState(capabilities.deployment, capabilities.states, "feedback") !== "unsupported"
  );
});
/**
 * 引导页应用更新入口（PSU-2.335）：仅本机桌面端出现，用于卡在解密/建档前
 * 手动检查更新或切换「接收测试版（preview）」并执行 v2 热更新，无需放开整页 `/settings`。
 */
const onboardingUpdateAvailable = computed(
  () =>
    props.variant === "onboarding" &&
    api !== null &&
    capabilities.deployment === "local" &&
    capabilityState(capabilities.deployment, capabilities.states, "local-settings") !== "unsupported",
);
const onboardingUpdateOpen = ref(false);
const openOnboardingUpdates = (): void => {
  if (!onboardingUpdateAvailable.value) return;
  onboardingUpdateOpen.value = true;
};
const closeOnboardingUpdates = (): void => {
  onboardingUpdateOpen.value = false;
};
const onboardingUpdatesQuery = (): unknown => {
  const current = router?.currentRoute.value as { query?: Record<string, unknown> } | undefined;
  return current?.query?.updates;
};
const consumeOnboardingUpdatesQuery = (): void => {
  if (!onboardingUpdateAvailable.value || router === null) return;
  const current = router.currentRoute.value as
    | { path: string; query?: Record<string, unknown>; hash?: string }
    | undefined;
  if (current?.query?.updates !== "1") return;
  onboardingUpdateOpen.value = true;
  const nextQuery = { ...current.query };
  delete nextQuery.updates;
  if (typeof router.replace === "function") {
    void router.replace({
      path: current.path,
      query: nextQuery as Record<string, string | null | (string | null)[]>,
      hash: current.hash ?? "",
    });
  }
};
if (props.variant === "onboarding") {
  watch(
    [onboardingUpdateAvailable, onboardingUpdatesQuery],
    ([ready]) => {
      if (ready) consumeOnboardingUpdatesQuery();
    },
    { immediate: true },
  );
}
/**
 * 反馈 UI 由平台统一下发（`SCN-FWB-118`），本仓只挂这一个入口。
 * 本机桌面端任意页面点顶栏反馈时，若本机诊断汇总存在最近故障或失败项，
 * 自动附带最新脱敏诊断摘要（`diag.v1`）并默认切到「报错」模式；环境正常时仍走普通反馈。
 */
let feedbackOpening = false;
const openFeedback = async (): Promise<void> => {
  if (api === null || feedbackOpening) return;
  feedbackOpening = true;
  try {
    if (capabilities.deployment === "local") {
      await openDiagnosticFeedback(api, router, { forceBug: false });
      return;
    }
    await openPlatformFeedback(api, router);
  } catch {
    // 反馈浮层加载或挂载失败时兜底，避免未捕获 Promise 拒绝。
  } finally {
    feedbackOpening = false;
  }
};

const toggleAccountSwitcher = (): void => {
  if (!switcherAvailable.value) return;
  accountSwitcherOpen.value = !accountSwitcherOpen.value;
  if (accountSwitcherOpen.value) switcher.clearError();
};

const prefetchSyncHealth = (): void => {
  const accountId = workspaceAccountId.value;
  if (
    props.variant !== "app" ||
    !shellMeta.value.supportsLocalChrome ||
    api === null ||
    queryClient === null ||
    accountId === null ||
    typeof api.getSyncHealth !== "function"
  ) {
    return;
  }
  void queryClient.prefetchQuery({
    queryKey: ["sync-health", accountId] as const,
    queryFn: () => api.getSyncHealth(accountId),
    staleTime: SYNC_HEALTH_STALE_MS,
  });
};

const openAccountSwitcher = (): void => {
  if (accountSwitcherOpen.value || !switcherAvailable.value) return;
  accountSwitcherTrigger.value?.focus();
  toggleAccountSwitcher();
};

// 按钮语义只在真能切换时挂上。远程端要等 v3 远端报出账号清单才算「真能切换」
// ——旧远端读侧没有账号维度，一个点不开的 `aria-haspopup` 会把这一枚能做什么
// 说错：「不属于这一端的入口不出现」，不是「出现了但没反应」。
const switcherTriggerBindings = computed(() =>
  switcherAvailable.value
    ? {
        type: "button",
        "aria-haspopup": "dialog",
        "aria-expanded": accountSwitcherOpen.value ? "true" : "false",
        "aria-controls": accountSwitcherOpen.value ? "account-switcher" : undefined,
        onClick: toggleAccountSwitcher,
      }
    : {},
);

const SKIP_LINK_TAB_WINDOW_MS = 150;
const skipLink = ref<HTMLAnchorElement | null>(null);
const skipLinkRevealed = ref(false);
let lastIntentionalTabAt: number | null = null;

const nowMs = (): number => globalThis.performance.now();

const dismissSkipLink = (): void => {
  lastIntentionalTabAt = null;
  skipLinkRevealed.value = false;
  const el = skipLink.value;
  if (el !== null && globalThis.document.activeElement === el) {
    el.blur();
  }
};

const onSkipLinkFocus = (): void => {
  const armedAt = lastIntentionalTabAt;
  lastIntentionalTabAt = null;
  const isIntentionalTab =
    armedAt !== null &&
    nowMs() - armedAt <= SKIP_LINK_TAB_WINDOW_MS &&
    globalThis.document.visibilityState !== "hidden";
  if (!isIntentionalTab) {
    skipLinkRevealed.value = false;
    skipLink.value?.blur();
    return;
  }
  skipLinkRevealed.value = true;
};

const onSkipLinkBlur = (): void => {
  skipLinkRevealed.value = false;
};

const onSkipLinkClick = (event: MouseEvent): void => {
  const main = globalThis.document.getElementById("main-content");
  if (main instanceof HTMLElement) {
    event.preventDefault();
    skipLinkRevealed.value = false;
    lastIntentionalTabAt = null;
    main.focus({ preventScroll: true });
    return;
  }
  dismissSkipLink();
};

const onSkipLinkOutsidePointer = (event: Event): void => {
  const el = skipLink.value;
  const target = event.target;
  if (el !== null && target instanceof Node && el.contains(target)) {
    return;
  }
  if (
    lastIntentionalTabAt !== null ||
    skipLinkRevealed.value ||
    (el !== null && globalThis.document.activeElement === el)
  ) {
    dismissSkipLink();
  }
};

const onDocumentWheel = (): void => {
  if (
    skipLinkRevealed.value ||
    (skipLink.value !== null && globalThis.document.activeElement === skipLink.value)
  ) {
    dismissSkipLink();
  }
};

const onWindowBlur = (): void => {
  dismissSkipLink();
};

const onWindowFocus = (): void => {
  lastIntentionalTabAt = null;
};

const onVisibilityChange = (): void => {
  if (globalThis.document.visibilityState === "hidden") {
    dismissSkipLink();
  } else {
    lastIntentionalTabAt = null;
  }
};

const onDocumentPointerDown = (event: PointerEvent): void => {
  const target = event.target;
  if (
    accountSwitcherOpen.value &&
    target instanceof Node &&
    accountSwitcherWrap.value !== null &&
    !accountSwitcherWrap.value.contains(target)
  ) {
    closeAccountSwitcher(false);
  }
};

const onDocumentKeyDown = (event: KeyboardEvent): void => {
  if (event.key === "Escape" && accountSwitcherOpen.value) {
    event.preventDefault();
    closeAccountSwitcher(true);
    return;
  }
  if (
    event.key === "Escape" &&
    !event.isComposing &&
    (skipLinkRevealed.value ||
      (skipLink.value !== null && globalThis.document.activeElement === skipLink.value))
  ) {
    event.preventDefault();
    dismissSkipLink();
    return;
  }
  if (
    !event.defaultPrevented &&
    event.key === "Tab" &&
    !event.altKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.isComposing
  ) {
    lastIntentionalTabAt = nowMs();
  } else if (event.key !== "Shift") {
    lastIntentionalTabAt = null;
  }
};

if (route !== null) {
  watch(
    () => route.fullPath,
    () => {
      closeAccountSwitcher(false);
      closeMobileMore(false);
      dismissSkipLink();
    },
  );
}

onMounted(() => {
  globalThis.document.addEventListener("pointerdown", onDocumentPointerDown);
  globalThis.document.addEventListener("pointerdown", onSkipLinkOutsidePointer, true);
  globalThis.document.addEventListener("mousedown", onSkipLinkOutsidePointer, true);
  globalThis.document.addEventListener("wheel", onDocumentWheel, { passive: true });
  globalThis.document.addEventListener("keydown", onDocumentKeyDown);
  globalThis.document.addEventListener("visibilitychange", onVisibilityChange);
  globalThis.addEventListener("blur", onWindowBlur);
  globalThis.addEventListener("focus", onWindowFocus);
  if (props.variant === "onboarding") {
    globalThis.addEventListener("chat-archive:open-update-settings", openOnboardingUpdates);
  }
});

onBeforeUnmount(() => {
  titlebarDrag.dispose();
  globalThis.document.removeEventListener("pointerdown", onDocumentPointerDown);
  globalThis.document.removeEventListener("pointerdown", onSkipLinkOutsidePointer, true);
  globalThis.document.removeEventListener("mousedown", onSkipLinkOutsidePointer, true);
  globalThis.document.removeEventListener("wheel", onDocumentWheel);
  globalThis.document.removeEventListener("keydown", onDocumentKeyDown);
  globalThis.document.removeEventListener("visibilitychange", onVisibilityChange);
  globalThis.removeEventListener("blur", onWindowBlur);
  globalThis.removeEventListener("focus", onWindowFocus);
  if (props.variant === "onboarding") {
    globalThis.removeEventListener("chat-archive:open-update-settings", openOnboardingUpdates);
  }
});
</script>

<template>
  <div
    class="app-frame"
    :class="{ 'is-app-shell': variant === 'app' }"
  >
    <a
      ref="skipLink"
      class="skip-link"
      :class="{ 'is-revealed': skipLinkRevealed }"
      href="#main-content"
      @focus="onSkipLinkFocus"
      @blur="onSkipLinkBlur"
      @click="onSkipLinkClick"
    >跳到主要内容</a>

    <div
      v-if="variant === 'onboarding'"
      class="onboarding-shell"
    >
      <div
        class="onboarding-topbar"
        :class="{
          'has-native-controls': nativeWindowReady,
          'has-macos-chrome': macosChromeReady,
          'is-macos-fullscreen': macosFullscreen,
          'has-topbar-extra': Boolean($slots['topbar-extra']),
        }"
        :data-window-drag-region="titlebarDragReady ? 'true' : undefined"
        @mousedown="titlebarDrag.onMouseDown"
        @dblclick="titlebarDrag.onDoubleClick"
        @dragstart="titlebarDrag.onDragStart"
      >
        <div
          class="brand-row"
          role="img"
          :aria-label="shellMeta.brandAriaLabel"
        >
          <img
            class="brand-mark"
            :src="brandMark"
            alt=""
            aria-hidden="true"
          >
          <div class="brand-name">
            聊册
          </div>
        </div>
        <div
          v-if="$slots['topbar-extra']"
          class="onboarding-topbar-extra"
        >
          <span
            class="topbar-divider"
            aria-hidden="true"
          />
          <slot name="topbar-extra" />
        </div>
        <div
          v-if="titlebarDragReady"
          class="native-title-drag"
          aria-hidden="true"
        />
        <div
          v-if="onboardingUpdateAvailable || feedbackAvailable"
          class="onboarding-topbar-end"
        >
          <button
            v-if="onboardingUpdateAvailable"
            data-feedback-action="检查更新"
            class="topbar-feedback onboarding-update"
            type="button"
            aria-label="检查更新"
            title="检查更新或切换测试版"
            @click="openOnboardingUpdates"
          >
            <RefreshCw
              data-feedback-unmask="system-icon"
              :size="15"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span>检查更新</span>
          </button>
          <button
            v-if="feedbackAvailable"
            data-feedback-action="反馈"
            class="topbar-feedback onboarding-feedback"
            type="button"
            aria-label="遇到问题？反馈"
            title="反馈问题"
            @click="openFeedback"
          >
            <MessageCircle
              data-feedback-unmask="system-icon"
              :size="15"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span>遇到问题？反馈</span>
          </button>
        </div>
        <NativeWindowControls
          ref="nativeControls"
          @ready="onNativeWindowsReady"
          @chrome-change="onNativeChromeChange"
        />
      </div>
      <main
        id="main-content"
        class="onboarding-step"
        tabindex="-1"
      >
        <slot />
      </main>
      <OnboardingUpdateDialog
        v-if="onboardingUpdateOpen && onboardingUpdateAvailable"
        @close="closeOnboardingUpdates"
      />
    </div>

    <template v-else>
      <header
        class="app-topbar"
        :class="{
          'has-native-controls': nativeWindowReady,
          'has-macos-chrome': macosChromeReady,
          'is-macos-fullscreen': macosFullscreen,
        }"
        :data-window-drag-region="titlebarDragReady ? 'true' : undefined"
        @mousedown="titlebarDrag.onMouseDown"
        @dblclick="titlebarDrag.onDoubleClick"
        @dragstart="titlebarDrag.onDragStart"
      >
        <div
          class="brand"
          role="img"
          :aria-label="shellMeta.brandAriaLabel"
        >
          <img
            class="brand-mark"
            :src="brandMark"
            alt=""
            aria-hidden="true"
          >
          <div class="brand-name">
            聊册
          </div>
        </div>
        <div
          class="topbar-divider"
          aria-hidden="true"
        />
        <div
          v-if="accountLabel"
          ref="accountSwitcherWrap"
          class="account-switcher-wrap"
        >
          <component
            :is="switcherAvailable ? 'button' : 'div'"
            ref="accountSwitcherTrigger"
            data-feedback-action="切换账号"
            class="account-chip"
            :class="{ 'account-switcher-trigger': switcherAvailable }"
            v-bind="switcherTriggerBindings"
          >
            <AvatarBadge
              :name="accountLabel ?? ''"
              :src="accountAvatar"
              :alt="`${accountLabel ?? '当前账号'}的头像`"
              size="sm"
            />
            <span data-feedback-mask="account-name">{{ accountLabel }}</span>
            <ChevronDown
              v-if="switcherAvailable"
              data-feedback-unmask="system-icon"
              class="account-switcher-chevron"
              :size="12"
              :stroke-width="1.5"
              aria-hidden="true"
            />
          </component>
          <div
            v-if="accountSwitcherOpen"
            class="account-switcher-layer"
            @pointerdown.self="closeAccountSwitcher(false)"
          >
            <section
              id="account-switcher"
              class="account-switcher-sheet"
              role="dialog"
              aria-label="切换微信账号"
              :aria-busy="switcherBusy"
            >
              <header class="account-switcher-head">
                <div>
                  <strong>切换微信账号</strong>
                  <small>{{ shellMeta.switcherSubtitle }}</small>
                </div>
                <button
                  class="account-switcher-close"
                  type="button"
                  aria-label="关闭账号面板"
                  @click="closeAccountSwitcher(true)"
                >
                  <X
                    data-feedback-unmask="system-icon"
                    :size="18"
                    :stroke-width="1.8"
                    aria-hidden="true"
                  />
                </button>
              </header>
              <!-- 一行两个动作：切到这个号（主按钮）、把它钉成默认（图钉）。
                   所以这一行是个容器而不是按钮——按钮不能嵌套按钮。 -->
              <div class="account-switcher-list">
                <div
                  v-for="entry in switcherEntries"
                  :key="entry.id"
                  class="account-switcher-option"
                  data-feedback-mask="account-name"
                  :class="{ 'is-selected': entry.selected }"
                  role="group"
                  :aria-label="entry.label"
                >
                  <button
                    class="account-switcher-pick"
                    type="button"
                    :data-account-id="entry.id"
                    :aria-current="entry.selected ? 'true' : undefined"
                    :disabled="switcherBusy"
                    @click="onSelectEntry(entry.id)"
                  >
                    <AvatarBadge
                      :name="entry.label"
                      :src="entry.avatarRef"
                      :alt="`${entry.label}的头像`"
                      size="md"
                    />
                    <span class="account-switcher-copy">
                      <strong>
                        {{ entry.label }}
                        <span
                          v-if="entry.isDefault"
                          class="account-default-badge"
                        >默认</span>
                      </strong>
                      <small v-if="entry.subLabel">{{ entry.subLabel }}</small>
                    </span>
                    <Check
                      v-if="entry.selected"
                      data-feedback-unmask="system-icon"
                      :size="18"
                      :stroke-width="2"
                      aria-label="当前账号"
                    />
                  </button>
                  <button
                    v-if="pinningAvailable"
                    class="account-switcher-pin"
                    :class="{ 'is-pinned': entry.isDefault }"
                    type="button"
                    :data-pin-account-id="entry.id"
                    :aria-pressed="entry.isDefault ? 'true' : 'false'"
                    :aria-label="
                      entry.isDefault
                        ? `取消默认账号：${entry.label}`
                        : `设为默认账号：${entry.label}`
                    "
                    :disabled="switcherBusy"
                    @click="togglePin(entry.id)"
                  >
                    <Pin
                      data-feedback-unmask="system-icon"
                      :size="19"
                      :stroke-width="1.7"
                      :fill="entry.isDefault ? 'currentColor' : 'none'"
                      aria-hidden="true"
                    />
                  </button>
                </div>
              </div>
              <!-- 现在生效的是哪一条，如实写出来：设定只在这台设备上，
                   而「没设默认」与「设了但它没了」是两种不同的处境。 -->
              <p
                v-if="pinningAvailable"
                class="account-switcher-foot"
              >
                <template v-if="pinnedAccountLost">
                  原来设的默认账号已不在这份档案里，先显示「<span data-feedback-mask="account-name">{{ accountLabel }}</span>」。点图钉重新指定。
                </template>
                <template v-else-if="pinnedEntry !== null">
                  每次打开都从「<span data-feedback-mask="account-name">{{ pinnedEntry.label }}</span>」开始，只在这台设备上生效。
                  <AppAction
                    class="account-default-clear"
                    variant="inline"
                    type="button"
                    :disabled="switcherBusy"
                    @click="togglePin(pinnedEntry.id)"
                  >
                    取消默认
                  </AppAction>
                </template>
                <template v-else>
                  还没设默认，打开时显示上次看过的账号。点右边的图钉把某个号钉住。
                </template>
              </p>
              <p
                v-if="switcher.errorMessage.value !== null"
                class="account-switch-error"
                role="alert"
              >
                {{ switcher.errorMessage.value }}
              </p>
              <!-- 添加账号是本地档案的动作（要跑引导、扫源），远程端只读，
                   面板里不摆一个通向不存在流程的按钮。 -->
              <AppAction
                v-if="shellMeta.supportsAccountAdd"
                data-feedback-action="添加微信号"
                class="account-add"
                variant="secondary"
                type="button"
                :disabled="switcherBusy"
                @click="addAccount"
              >
                添加微信号
              </AppAction>
            </section>
          </div>
        </div>
        <!-- 只说这是哪一端，不再承诺「数据不上传」：开了远程同步以后那句不成立。
             挨着账号放，是因为它描述的是「你正在看的这份档案」，不是一个入口。 -->
        <span
          class="local-pill"
          :class="{ 'is-remote': shellMeta.isRemote }"
        >{{ shellMeta.pillLabel }}</span>
        <div
          v-if="titlebarDragReady"
          class="native-title-drag"
          aria-hidden="true"
        />
        <div class="topbar-end">
          <div
            v-if="shellMeta.supportsLocalChrome"
            class="topbar-task-slot"
          >
            <ImportProgressBanner />
            <SyncProgressBanner />
          </div>
          <RouterLink
            v-if="healthEntry !== null"
            data-feedback-action="同步健康"
            class="topbar-health"
            :to="healthEntry.to"
            :aria-current="currentPath === healthEntry.to ? 'page' : undefined"
            @pointerenter="prefetchSyncHealth"
            @focus="prefetchSyncHealth"
          >
            同步健康
          </RouterLink>
          <OpenRemoteWeb
            v-if="showsRemoteWebEntry"
            compact
            class="topbar-workspace-switch"
          />
          <!-- 上面两个是去别的地方（文字），下面两个是这一端的工具（图标）。
               原来五个入口四种样式，看不出哪几个是一类。 -->
          <span
            v-if="settingsEntry !== null || feedbackAvailable"
            class="topbar-end-divider"
            aria-hidden="true"
          />
          <button
            v-if="feedbackAvailable"
            data-feedback-action="反馈"
            class="topbar-feedback topbar-icon"
            type="button"
            aria-label="反馈"
            title="反馈"
            @click="openFeedback"
          >
            <MessageCircle
              data-feedback-unmask="system-icon"
              :size="18"
              :stroke-width="1.8"
              aria-hidden="true"
            />
          </button>
          <UpdateEntryPrompt
            v-if="settingsEntry !== null && shellMeta.supportsUpdatePrompt"
            :to="settingsEntry.to"
            :current="currentPath === settingsEntry.to"
          />
          <RemoteUpdateEntryPrompt
            v-else-if="settingsEntry !== null && remoteUpdatePromptEnabled"
            :to="settingsEntry.to"
            :current="currentPath === settingsEntry.to"
          />
          <RouterLink
            v-else-if="settingsEntry !== null"
            data-feedback-action="设置"
            class="topbar-settings topbar-icon"
            :to="settingsEntry.to"
            title="设置"
            :aria-current="currentPath === settingsEntry.to ? 'page' : undefined"
          >
            <Settings
              data-feedback-unmask="system-icon"
              :size="18"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span class="topbar-icon-label">设置</span>
          </RouterLink>
        </div>
        <NativeWindowControls
          v-if="shellMeta.supportsLocalChrome"
          ref="nativeControls"
          @ready="onNativeWindowsReady"
          @chrome-change="onNativeChromeChange"
        />
      </header>
      <!-- 对话框不在这棵树上：widget 自己挂一个带 Shadow DOM 的宿主元素到
           `document.body`，样式与宿主页面互不影响。「只在打开时挂载」那条评审结论
           （P1-6）照旧成立，而且更彻底——关闭时整个实例连同录屏缓冲、截图附件与
           用户填的正文一起销毁，没有任何东西跟着会话常驻。 -->
      <div class="app-body">
        <nav
          class="icon-nav app-bottom-nav"
          :aria-label="shellMeta.navAriaLabel"
        >
          <template
            v-for="item in navItems"
            :key="item.id"
          >
            <RouterLink
              class="workspace-nav-link"
              :class="{ 'is-mobile-overflow': mobileOverflowIds.has(item.id) }"
              data-feedback-action="侧栏导航"
              :to="item.to"
              :aria-current="currentPath === item.to ? 'page' : undefined"
              :data-capability-state="item.state"
            >
              <component
                :is="NAV_ICONS[item.icon]"
                data-feedback-unmask="system-icon"
                :size="20"
                :stroke-width="1.8"
                aria-hidden="true"
              />
              {{ item.label }}
              <!-- 属于本端但还没配好的入口照常出现，只是如实标出来；
                   藏起来会让用户以为软件没这功能。 -->
              <small
                v-if="item.state === 'not_configured'"
                class="nav-unconfigured"
              >未配置</small>
            </RouterLink>
          </template>
          <button
            v-if="hasMobileOverflow"
            ref="mobileMoreTrigger"
            type="button"
            class="workspace-nav-more"
            :class="{ 'is-active': mobileOverflowActive || mobileMoreOpen }"
            data-feedback-action="更多导航"
            aria-haspopup="dialog"
            :aria-expanded="mobileMoreOpen ? 'true' : 'false'"
            :aria-controls="mobileMoreOpen ? 'mobile-nav-more-sheet' : undefined"
            @click="mobileMoreOpen = !mobileMoreOpen"
          >
            <Ellipsis
              data-feedback-unmask="system-icon"
              :size="20"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            更多
          </button>
        </nav>
        <main
          id="main-content"
          class="app-main"
          :class="{ 'is-workspace-canvas': isWorkspaceCanvas }"
          :data-scroll-owner="isWorkspaceCanvas ? 'component' : 'page'"
          tabindex="-1"
        >
          <slot
            :workspace-account-id="workspaceAccountId"
            :open-account-switcher="switcherEntries.length > 1 ? openAccountSwitcher : undefined"
          />
        </main>
      </div>
      <Teleport to="body">
        <div
          v-if="mobileMoreOpen && hasMobileOverflow"
          class="nav-more-backdrop"
          @pointerdown.self="closeMobileMore(true)"
        >
          <section
            id="mobile-nav-more-sheet"
            ref="mobileMoreSheet"
            class="nav-more-sheet"
            role="dialog"
            aria-modal="true"
            aria-label="更多功能"
            tabindex="-1"
            @keydown="onMobileMoreKeydown"
          >
            <header class="nav-more-head">
              <strong>更多功能</strong>
              <button
                ref="mobileMoreInitial"
                class="nav-more-close"
                type="button"
                aria-label="关闭更多功能"
                @click="closeMobileMore(true)"
              >
                <X
                  data-feedback-unmask="system-icon"
                  :size="18"
                  :stroke-width="1.8"
                  aria-hidden="true"
                />
              </button>
            </header>
            <div class="nav-more-list">
              <RouterLink
                v-for="item in mobileOverflowItems"
                :key="item.id"
                class="workspace-nav-link nav-more-item"
                data-feedback-action="侧栏导航"
                :to="item.to"
                :aria-current="currentPath === item.to ? 'page' : undefined"
                :data-capability-state="item.state"
                @click="closeMobileMore(false)"
              >
                <component
                  :is="NAV_ICONS[item.icon]"
                  data-feedback-unmask="system-icon"
                  :size="18"
                  :stroke-width="1.8"
                  aria-hidden="true"
                />
                <span>{{ item.label }}</span>
                <small
                  v-if="item.state === 'not_configured'"
                  class="nav-unconfigured"
                >未配置</small>
              </RouterLink>
            </div>
          </section>
        </div>
      </Teleport>
    </template>
  </div>
</template>
