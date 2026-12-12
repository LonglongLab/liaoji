<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";
import AppNotice from "@/components/ui/AppNotice.vue";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useArchiveApi } from "@/api/injection";
import AppShell from "@/components/AppShell.vue";
import PasswordInput from "@/components/PasswordInput.vue";
import { prefetchRouteChunks, scheduleRoutePrefetch } from "@/lib/routePrefetch";
import { isWebAuthnAvailable } from "@/lib/webauthn";
import { unlockNextPath } from "@/lib/workspaceRouting";
import { useRemoteAuthStore } from "@/stores/remoteAuth";
import { useCapabilityStore } from "@/stores/capabilities";
import { useReauthStore } from "@/stores/reauth";

const api = useArchiveApi();
const auth = useRemoteAuthStore();
const router = useRouter();
const route = useRoute();
const consentId = computed(() => {
  const value = route.query.mcp_request;
  return typeof value === "string" && /^[A-Za-z0-9_-]{32}$/.test(value) ? value : null;
});
const additionTicket = computed(() => {
  const value = route.query.mcp_add;
  return typeof value === "string" && /^[A-Za-z0-9_=-]{80,8192}$/.test(value) ? value : null;
});

const password = ref("");
const secondFactor = ref("");
const signedIn = ref(false);
const entering = ref(false);
const navigationError = ref<string | null>(null);
let stopPrefetch: (() => void) | undefined;

const nextRouteTarget = computed(() =>
  consentId.value !== null || additionTicket.value !== null
    ? "/remote/settings"
    : unlockNextPath(route.query.next),
);

onMounted(() => {
  stopPrefetch = scheduleRoutePrefetch(router, nextRouteTarget.value);
});

onBeforeUnmount(() => {
  stopPrefetch?.();
});

// 退避剩余秒数由服务端的 `Retry-After` 给，不在前端自己倒数：本地时钟与
// 服务端时钟对不上时，倒数到 0 却仍然被拒，比直接说「请稍后重试」更糟。
const throttledSeconds = computed(() => auth.failure?.retryAfterSeconds ?? null);
const errorText = computed(() => navigationError.value ?? auth.failure?.message ?? null);
const formBusy = computed(() => auth.busy || entering.value);
const submitLabel = computed(() => {
  if (entering.value) return "正在进入…";
  return auth.busy ? "正在登录……" : "登录";
});

const submit = async (): Promise<void> => {
  if (formBusy.value || (!signedIn.value && password.value === "")) return;
  navigationError.value = null;
  prefetchRouteChunks(router, nextRouteTarget.value);
  if (!signedIn.value) {
    const ok = await auth.signIn(api, password.value, secondFactor.value);
    if (!ok) return;
    signedIn.value = true;
    password.value = "";
    secondFactor.value = "";
  }
  entering.value = true;
  try {
    if (consentId.value !== null || additionTicket.value !== null) {
      await router.replace({
        path: "/remote/settings",
        query: { mcp_request: consentId.value ?? undefined, mcp_add: additionTicket.value ?? undefined },
        hash: "#agent-access",
      });
      return;
    }
    if (useCapabilityStore().states["browser-session"] === "available" && isWebAuthnAvailable()) {
      const reauth = useReauthStore();
      if (await reauth.refresh(api) && reauth.supported && !reauth.enabled) {
        auth.presentQuickUnlockIntro();
      }
    }
    // 去哪儿由守卫按本端能力决定；这里只是把地址栏推离登录页。
    await router.replace(unlockNextPath(route.query.next));
  } catch {
    entering.value = false;
    navigationError.value = "页面加载没有完成，请再试一次。";
  }
};
</script>

<template>
  <AppShell
    variant="onboarding"
    :account-name="undefined"
  >
    <section class="remote-unconfigured">
      <div class="remote-unconfigured-card auth-card">
        <h1>登录远程归档</h1>
        <p>{{ consentId || additionTicket ? "登录后继续授权。" : "这台服务器保存着已同步的聊天记录。请输入登录口令。" }}</p>

        <form
          class="auth-form"
          @submit.prevent="submit"
        >
          <label
            class="auth-label"
            for="remote-password"
          >登录口令</label>
          <PasswordInput
            id="remote-password"
            v-model="password"
            autocomplete="current-password"
            :disabled="formBusy"
            @input="auth.clearFailure(); navigationError = null"
          />

          <label
            class="auth-label"
            for="remote-second-factor"
          >两步验证码</label>
          <input
            id="remote-second-factor"
            v-model="secondFactor"
            type="text"
            autocomplete="one-time-code"
            placeholder="未开启可留空"
            aria-describedby="remote-second-factor-note"
            :disabled="formBusy"
            @input="auth.clearFailure(); navigationError = null"
          >
          <p
            id="remote-second-factor-note"
            class="action-note auth-note"
          >
            未开启两步验证可留空；已开启时填写验证码，恢复码也填在这里。
          </p>

          <AppAction
            data-feedback-action="登录"
            class="button primary large"
            variant="primary"
            type="submit"
            :disabled="formBusy || (!signedIn && password === '')"
            :aria-busy="formBusy ? true : undefined"
          >
            <span
              v-if="formBusy"
              class="app-unlock-spinner"
              aria-hidden="true"
            />
            {{ submitLabel }}
          </AppAction>
        </form>

        <AppNotice
          v-if="errorText !== null"
          tone="danger"
          layout="inline"
          title="无法登录"
          class="auth-error"
        >
          <p>
            {{ errorText }}
            <span v-if="throttledSeconds !== null">请等待约 {{ throttledSeconds }} 秒后重试。</span>
          </p>
        </AppNotice>

        <div class="action-note auth-reset">
          <strong>忘记口令</strong>
          <p>请联系服务器管理员重置。重置后，按管理员提供的步骤重新设置登录口令。</p>
        </div>
      </div>
    </section>
  </AppShell>
</template>
