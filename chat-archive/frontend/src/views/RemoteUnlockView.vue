<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import { Check, Fingerprint, Lock } from "@lucide/vue";
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useArchiveApi } from "@/api/injection";
import AppShell from "@/components/AppShell.vue";
import PasswordInput from "@/components/PasswordInput.vue";
import { localUnlockMethod } from "@/lib/appLock";
import { startClock } from "@/lib/clock";
import { prefetchRouteChunks, scheduleRoutePrefetch } from "@/lib/routePrefetch";
import { isWebAuthnAvailable } from "@/lib/webauthn";
import { unlockNextPath } from "@/lib/workspaceRouting";
import { useReauthStore } from "@/stores/reauth";
import { useRemoteAuthStore } from "@/stores/remoteAuth";

/**
 * 锁定页（PSU-2.221，原型 #p21；PSU-2.320 补齐认证后进入态与目标路由预热）。
 * 参照手机锁屏：指纹 / 面容 / Windows Hello 是本机的便捷解锁，登录口令是兜底。
 *
 * 系统验证框只在点了主按钮之后才弹：页面自己弹既会被 Safari 拒（没有用户手势），
 * 也会在人还没准备好时打扰他。认证通过后立即切到「已验证 / 正在进入…」并持续锁定
 * 所有按钮直到路由真正切换，避免目标页面 chunk 加载期间恢复空闲态导致重复点击。
 */
const FAILURES_BEFORE_PASSWORD = 3;
const SLOW_ENTERING_MS = 2_500;

type UnlockPhase =
  | "idle"
  | "waiting_system"
  | "verifying_system"
  | "verifying_password"
  | "entering";

const api = useArchiveApi();
const reauth = useReauthStore();
const auth = useRemoteAuthStore();
const router = useRouter();
const route = useRoute();

const method = localUnlockMethod();
const browserReady = isWebAuthnAvailable();
const phase = ref<UnlockPhase>("idle");
const unlockedVia = ref<"system" | "password">("system");
const slowEntering = ref(false);
const failures = ref(0);
const passwordOpen = ref(false);
const password = ref("");
const passwordError = ref<string | null>(null);
const passwordInput = ref<{ focus?: () => void } | null>(null);
const unlockError = ref<string | null>(null);
const waitSeconds = ref(0);
let stopWaitTimer: (() => void) | undefined;
let stopPrefetch: (() => void) | undefined;
let slowEnteringTimer: ReturnType<typeof globalThis.setTimeout> | undefined;

const targetPath = computed(() => unlockNextPath(route.query.next));

const clearSlowTimer = (): void => {
  if (slowEnteringTimer !== undefined) {
    globalThis.clearTimeout(slowEnteringTimer);
    slowEnteringTimer = undefined;
  }
};

const warmTargetRoute = (): void => {
  prefetchRouteChunks(router, targetPath.value);
};

onMounted(() => {
  // 只为知道服务器这一半还能不能用通行密钥；读不到就按能用处理，点了再说。
  void reauth.refresh(api);
  // 空闲静默预加载目标工作区的公开静态 chunk，缩短认证后的页面切换等待（PSU-2.320）。
  stopPrefetch = scheduleRoutePrefetch(router, targetPath.value);
});

onBeforeUnmount(() => {
  stopWaitTimer?.();
  stopPrefetch?.();
  clearSlowTimer();
  reauth.setEntering(false);
});

/** 系统验证这条路走不通：浏览器不支持，或服务器没配置 WebAuthn。 */
const passkeyUnavailable = computed(() => !browserReady || reauth.state?.supported === false);
const passwordOnly = computed(() => reauth.state !== null && (!reauth.enabled || !reauth.state.has_passkeys));
const passwordShown = computed(
  () =>
    passwordOpen.value ||
    passkeyUnavailable.value ||
    passwordOnly.value ||
    (phase.value === "entering" && unlockedVia.value === "password"),
);

const startWait = (seconds: number): void => {
  stopWaitTimer?.();
  waitSeconds.value = seconds;
  stopWaitTimer = startClock(() => {
    waitSeconds.value -= 1;
    if (waitSeconds.value <= 0) {
      stopWaitTimer?.();
      stopWaitTimer = undefined;
      waitSeconds.value = 0;
      unlockError.value = null;
    }
  });
};

const isEntering = computed(() => phase.value === "entering");
const isSystemWorking = computed(
  () => phase.value === "waiting_system" || phase.value === "verifying_system",
);
const isWorking = computed(() => phase.value !== "idle" || reauth.busy);
const systemButtonSpinner = computed(
  () => isSystemWorking.value || (isEntering.value && unlockedVia.value === "system"),
);
const passwordButtonSpinner = computed(
  () =>
    phase.value === "verifying_password" ||
    (isEntering.value && unlockedVia.value === "password") ||
    (reauth.busy && !isSystemWorking.value),
);

const headingText = computed(() => (isEntering.value ? "已验证" : "已锁定"));
const subtitleText = computed(() => {
  if (isEntering.value) {
    return slowEntering.value ? "正在加载工作区，请稍候…" : "正在进入聊天记录…";
  }
  return "验证后继续查看，1 小时内免验";
});

const blocked = computed(() => passkeyUnavailable.value || isWorking.value || waitSeconds.value > 0);
const unlockLabel = computed(() => {
  if (passkeyUnavailable.value) return "这个浏览器用不了";
  if (waitSeconds.value > 0) return `${String(waitSeconds.value)} 秒后再试`;
  if (isEntering.value && unlockedVia.value === "system") return "正在进入…";
  if (phase.value === "verifying_system") return "正在验证…";
  if (phase.value === "waiting_system") return "等待验证…";
  return method.unlockLabel;
});
const shownError = computed(() => {
  if (isEntering.value) return null;
  return passkeyUnavailable.value ? "这个浏览器用不了系统验证，请用密码解锁" : unlockError.value;
});
const passwordBlocked = computed(
  () => (password.value === "" && !isEntering.value) || isWorking.value || waitSeconds.value > 0,
);
const passwordLabel = computed(() => {
  if (waitSeconds.value > 0) return `${String(waitSeconds.value)} 秒后再试`;
  if (isEntering.value && unlockedVia.value === "password") return "正在进入…";
  return passwordButtonSpinner.value ? "正在验证…" : "解锁";
});

const leave = async (): Promise<void> => {
  phase.value = "entering";
  reauth.setEntering(true);
  slowEntering.value = false;
  clearSlowTimer();
  slowEnteringTimer = globalThis.setTimeout(() => {
    slowEntering.value = true;
  }, SLOW_ENTERING_MS);
  try {
    // 回到锁定前原本要去的远程页面；`next` 不是站内远程路径时回会话列表。
    await router.replace(targetPath.value);
  } catch {
    clearSlowTimer();
    slowEntering.value = false;
    reauth.setEntering(false);
    phase.value = "idle";
    if (unlockedVia.value === "password") {
      passwordError.value = "页面加载没有完成，请再试一次";
    } else {
      unlockError.value = "页面加载没有完成，请再试一次";
    }
  }
};

const openPassword = async (): Promise<void> => {
  if (isWorking.value) return;
  passwordOpen.value = true;
  passwordError.value = null;
  await nextTick();
  passwordInput.value?.focus?.();
};

const unlock = async (): Promise<void> => {
  if (blocked.value) return;
  warmTargetRoute();
  unlockError.value = null;
  unlockedVia.value = "system";
  phase.value = "waiting_system";
  const ok = await reauth.unlock(api, {
    onStage: (stage) => {
      if (phase.value !== "entering") {
        phase.value = stage === "verifying" ? "verifying_system" : "waiting_system";
      }
    },
  });
  if (ok) {
    await leave();
    return;
  }
  phase.value = "idle";
  const failure = reauth.failure;
  reauth.clearFailure();
  if (failure?.retryAfterSeconds !== null && failure?.retryAfterSeconds !== undefined) {
    unlockError.value = "试太多次了";
    startWait(failure.retryAfterSeconds);
    return;
  }
  if (failure?.code === "WEBAUTHN_CANCELLED") {
    unlockError.value = "已取消，再试一次";
  } else if (failure?.code === "REMOTE_REAUTH_REJECTED" || failure?.code === "WEBAUTHN_FAILED") {
    unlockError.value = "验证没通过，再试一次";
  } else {
    unlockError.value = failure?.message ?? "没有解锁，再试一次";
  }
  // 连续 3 次没通过：直接展开口令框（像手机指纹失败几次后转锁屏密码）。
  failures.value += 1;
  if (failures.value >= FAILURES_BEFORE_PASSWORD && !passwordOpen.value) await openPassword();
};

const submitPassword = async (): Promise<void> => {
  if (passwordBlocked.value) return;
  warmTargetRoute();
  passwordError.value = null;
  unlockedVia.value = "password";
  phase.value = "verifying_password";
  const ok = await reauth.unlockWithPassword(api, password.value);
  password.value = "";
  if (ok) {
    await leave();
    return;
  }
  phase.value = "idle";
  const failure = reauth.failure;
  reauth.clearFailure();
  if (failure?.retryAfterSeconds !== null && failure?.retryAfterSeconds !== undefined) {
    passwordError.value = "试太多次了";
    startWait(failure.retryAfterSeconds);
  } else if (failure?.code === "REMOTE_SIGN_IN_REJECTED") {
    passwordError.value = "口令不对";
  } else {
    passwordError.value = failure?.message ?? "没有解锁，再试一次";
  }
};

const signOut = async (): Promise<void> => {
  if (isWorking.value || auth.busy) return;
  await auth.signOut(api);
  await router.replace("/login");
};
</script>

<template>
  <AppShell
    variant="onboarding"
    :account-name="undefined"
  >
    <section class="remote-unconfigured">
      <div
        class="remote-unconfigured-card auth-card app-unlock-card"
        data-testid="remote-unlock"
      >
        <div class="app-unlock-main">
          <span
            class="app-lock-badge is-large"
            :class="{ 'is-pulsing': isSystemWorking, 'is-done': isEntering }"
            aria-hidden="true"
          >
            <Check
              v-if="isEntering"
              :size="36"
              :stroke-width="2.2"
              aria-hidden="true"
            />
            <Fingerprint
              v-else-if="isSystemWorking"
              :size="40"
              :stroke-width="1.6"
              aria-hidden="true"
            />
            <Lock
              v-else
              :size="36"
              :stroke-width="1.8"
              aria-hidden="true"
            />
          </span>
          <h1>{{ headingText }}</h1>
          <p
            class="app-unlock-sub"
            :class="{ 'is-entering': isEntering }"
            role="status"
            aria-live="polite"
          >
            {{ subtitleText }}
          </p>

          <AppAction
            v-if="!passwordOnly"
            data-feedback-action="解锁"
            data-testid="remote-unlock-passkey"
            class="button primary large app-unlock-button"
            variant="primary"
            type="button"
            :disabled="blocked"
            :aria-busy="systemButtonSpinner ? true : undefined"
            @pointerdown="warmTargetRoute"
            @click="unlock"
          >
            <span
              v-if="systemButtonSpinner"
              class="app-unlock-spinner"
              aria-hidden="true"
            />
            <Fingerprint
              v-else
              :size="18"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            {{ unlockLabel }}
          </AppAction>

          <p
            v-if="shownError !== null"
            class="app-unlock-error"
            role="alert"
          >
            <span aria-hidden="true">!</span>{{ shownError }}
          </p>

          <AppAction
            v-if="!passwordShown"
            class="app-unlock-link is-accent"
            variant="quiet"
            type="button"
            data-testid="remote-unlock-password-toggle"
            data-feedback-action="使用密码解锁"
            :disabled="isWorking"
            @click="openPassword"
          >
            使用密码解锁
          </AppAction>

          <!-- 口令兜底：同一张卡内展开，不换页。 -->
          <form
            v-else
            class="app-unlock-password"
            data-testid="remote-unlock-password"
            @submit.prevent="submitPassword"
          >
            <label
              class="auth-label"
              for="unlock-password"
            >登录口令</label>
            <PasswordInput
              id="unlock-password"
              ref="passwordInput"
              v-model="password"
              autocomplete="current-password"
              :disabled="isWorking"
              :aria-invalid="passwordError !== null"
              :aria-describedby="passwordError !== null ? 'unlock-password-error' : undefined"
              @input="passwordError = null"
            />
            <p
              v-if="passwordError !== null"
              id="unlock-password-error"
              class="app-lock-field-error"
              role="alert"
            >
              {{ passwordError }}
            </p>
            <AppAction
              class="button primary"
              variant="primary"
              type="submit"
              data-feedback-action="口令解锁"
              :disabled="passwordBlocked"
              :aria-busy="passwordButtonSpinner ? true : undefined"
            >
              <span
                v-if="passwordButtonSpinner"
                class="app-unlock-spinner"
                aria-hidden="true"
              />
              {{ passwordLabel }}
            </AppAction>
            <p class="app-unlock-password-note">
              和登录时用的口令相同
            </p>
          </form>

          <div class="app-unlock-links">
            <AppAction
              class="app-unlock-link"
              variant="quiet"
              type="button"
              data-feedback-action="退出登录"
              :disabled="auth.busy || isWorking"
              @click="signOut"
            >
              退出登录
            </AppAction>
          </div>
        </div>
      </div>
    </section>
  </AppShell>
</template>
