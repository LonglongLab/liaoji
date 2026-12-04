<script setup lang="ts">
import { computed, useId } from "vue";

import {
  THEME_DEFINITIONS,
  type ThemeDefinition,
  type ThemeId,
} from "@/lib/theme";
import { useThemeStore } from "@/stores/theme";

const themeStore = useThemeStore();
const followSwitchId = useId();

const followSystem = computed({
  get: () => themeStore.followSystem,
  set: (value: boolean) => {
    themeStore.setFollowSystem(value);
  },
});

const systemDarkLocked = computed(
  () => themeStore.followSystem && themeStore.systemDark,
);

const isActiveTheme = (id: ThemeId): boolean => themeStore.resolvedTheme === id;

const isLightPreference = (item: ThemeDefinition): boolean =>
  systemDarkLocked.value && item.scheme === "light" && themeStore.lightTheme === item.id;

const selectTheme = (id: ThemeId): void => {
  themeStore.setTheme(id);
};

const previewStyle = (item: ThemeDefinition): Record<string, string> => ({
  "--pv-canvas": item.preview.canvas,
  "--pv-head": item.preview.head,
  "--pv-other-bg": item.preview.otherBg,
  "--pv-other-ink": item.preview.otherInk,
  "--pv-self-bg": item.preview.selfBg,
  "--pv-self-ink": item.preview.selfInk,
  "--pv-accent": item.preview.accent,
  "--pv-rule": item.preview.rule,
  "--pv-stage-radius": item.id === "swiss-mono" ? "4px" : item.id === "linen-book" ? "10px" : "8px",
  "--pv-corner-shape": item.id === "swiss-mono" ? "round" : "squircle",
});
</script>

<template>
  <section
    class="settings-group appearance-panel"
    data-testid="appearance-settings"
  >
    <h3 class="settings-group-title">
      外观主题
    </h3>
    <p class="appearance-lead">
      仅保存在当前设备，切换后立即生效。
    </p>

    <div
      class="theme-grid"
      role="group"
      aria-label="选择页面主题风格"
    >
      <button
        v-for="item in THEME_DEFINITIONS"
        :key="item.id"
        type="button"
        class="theme-card"
        :class="{
          'is-active': isActiveTheme(item.id),
          'is-preferred-light': isLightPreference(item),
        }"
        :aria-pressed="isActiveTheme(item.id)"
        :data-testid="`theme-option-${item.id}`"
        @click="selectTheme(item.id)"
      >
        <span
          class="theme-preview"
          :class="{ 'has-tail': item.preview.tail, 'is-serif': item.preview.serif }"
          :style="previewStyle(item)"
          aria-hidden="true"
        >
          <span class="theme-preview-head">
            <span class="theme-preview-dot" />
            <span class="theme-preview-title" />
          </span>
          <span class="theme-preview-body">
            <span class="theme-preview-rail">
              <span class="theme-preview-nav is-active" />
              <span class="theme-preview-nav" />
              <span class="theme-preview-nav" />
            </span>
            <span class="theme-preview-stage">
              <span class="theme-preview-chat">
                <span class="theme-preview-bubble is-other">
                  <span class="theme-preview-line is-long" />
                  <span class="theme-preview-line is-short" />
                </span>
                <span class="theme-preview-bubble is-self">
                  <span class="theme-preview-line is-medium" />
                </span>
              </span>
            </span>
          </span>
        </span>

        <span class="theme-card-head">
          <span class="theme-card-name">{{ item.name }}</span>
          <span
            v-if="isActiveTheme(item.id)"
            class="theme-card-badge is-active"
          >使用中</span>
          <span
            v-else-if="isLightPreference(item)"
            class="theme-card-badge"
          >浅色首选</span>
          <span
            v-else-if="item.scheme === 'dark'"
            class="theme-card-badge"
          >深色</span>
        </span>
        <small class="theme-card-tagline">{{ item.tagline }}</small>
      </button>
    </div>

    <p
      v-if="systemDarkLocked"
      class="appearance-system-note"
      role="status"
      data-testid="theme-system-dark-note"
    >
      系统当前为深色模式，浅色时将切回已选浅色风格。
    </p>

    <div class="settings-list appearance-follow-list">
      <label
        class="settings-row appearance-follow-row"
        :for="followSwitchId"
      >
        <span class="settings-row-main">
          <span class="settings-row-title">跟随系统深浅</span>
          <span class="settings-row-sub">
            浅色沿用已选风格，深色自动切换曜墨深宵。
          </span>
        </span>
        <span class="settings-row-trail appearance-switch-hit">
          <input
            :id="followSwitchId"
            v-model="followSystem"
            class="settings-switch"
            type="checkbox"
            data-testid="theme-follow-system"
          >
        </span>
      </label>
    </div>
  </section>
</template>

<style scoped>
.appearance-lead {
  margin: -2px 0 12px;
  color: var(--ink-soft);
  font-size: 13px;
}

.theme-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}

.theme-card {
  display: flex;
  min-width: 0;
  min-height: 44px;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1.5px solid var(--rule);
  border-radius: var(--radius-card);
  background: var(--surface-pop);
  color: var(--ink);
  cursor: pointer;
  font: inherit;
  text-align: left;
  transition: border-color 140ms ease, background-color 140ms ease, box-shadow 140ms ease;
}

.theme-card:hover {
  border-color: var(--rule-strong);
  background: var(--surface);
}

.theme-card:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.theme-card.is-active {
  border-color: var(--accent-solid);
  box-shadow: 0 0 0 2px var(--focus-glow);
}

.theme-card.is-preferred-light {
  border-style: dashed;
  border-color: var(--accent-ink);
}

.theme-preview {
  display: flex;
  overflow: hidden;
  height: 78px;
  flex-direction: column;
  border: 1px solid var(--pv-rule);
  border-radius: calc(var(--radius-btn) - 1px);
  background: var(--pv-head);
}

.theme-preview-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 5px;
  height: 16px;
  padding: 0 7px;
  background: var(--pv-head);
}

.theme-preview-body {
  display: flex;
  min-height: 0;
  flex: 1;
  padding: 0 4px 4px 0;
}

.theme-preview-rail {
  display: flex;
  width: 14px;
  flex: none;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding-top: 4px;
}

.theme-preview-nav {
  width: 7px;
  height: 7px;
  border-radius: 3px;
  background: var(--pv-other-ink);
  opacity: 0.16;
}

.theme-preview-nav.is-active {
  background: var(--pv-accent);
  opacity: 0.72;
}

.theme-preview-stage {
  display: flex;
  overflow: hidden;
  min-width: 0;
  flex: 1;
  border: 1px solid var(--pv-rule);
  border-radius: var(--pv-stage-radius, 8px);
  background: var(--pv-canvas);
}

@supports (corner-shape: squircle) {
  .theme-card {
    corner-shape: var(--stage-corner-shape);
  }

  .theme-preview-stage {
    corner-shape: var(--pv-corner-shape, squircle);
  }
}

.theme-preview-dot {
  width: 7px;
  height: 7px;
  flex: none;
  border-radius: 50%;
  background: var(--pv-accent);
}

.theme-preview-title {
  width: 44px;
  height: 5px;
  border-radius: 99px;
  background: var(--pv-other-ink);
  opacity: 0.42;
}

.theme-preview.is-serif .theme-preview-title {
  height: 6px;
  border-radius: 1px;
}

.theme-preview-chat {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
  padding: 7px 8px;
}

.theme-preview-bubble {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 5px 7px;
  border-radius: 7px;
}

.theme-preview-bubble.is-other {
  align-self: flex-start;
  width: 66%;
  border: 1px solid var(--pv-rule);
  background: var(--pv-other-bg);
}

.theme-preview-bubble.is-self {
  align-self: flex-end;
  width: 52%;
  background: var(--pv-self-bg);
}

.theme-preview.has-tail .theme-preview-bubble.is-other {
  border-top-left-radius: 2px;
}

.theme-preview.has-tail .theme-preview-bubble.is-self {
  border-top-right-radius: 2px;
}

.theme-preview-line {
  display: block;
  height: 4px;
  border-radius: 99px;
  opacity: 0.56;
}

.theme-preview-bubble.is-other .theme-preview-line {
  background: var(--pv-other-ink);
}

.theme-preview-bubble.is-self .theme-preview-line {
  background: var(--pv-self-ink);
}

.theme-preview-line.is-long {
  width: 88%;
}

.theme-preview-line.is-short {
  width: 52%;
}

.theme-preview-line.is-medium {
  width: 78%;
}

.theme-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.theme-card-name {
  color: var(--ink-strong);
  font-size: 14px;
  font-weight: 700;
}

.theme-card-badge {
  flex: none;
  padding: 1px 7px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-pill);
  background: var(--surface-sunken);
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.4;
}

.theme-card-badge.is-active {
  border-color: var(--accent-solid);
  background: var(--accent-solid);
  color: var(--on-accent);
}

.theme-card-tagline {
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.45;
}

.appearance-system-note {
  margin: 10px 0 0;
  color: var(--ink-soft);
  font-size: 12.5px;
}

.appearance-follow-list {
  margin-top: 12px;
}

.appearance-follow-row {
  min-height: 56px;
  cursor: pointer;
}

.appearance-follow-row .settings-row-title,
.appearance-follow-row .settings-row-sub {
  display: block;
}

.appearance-switch-hit {
  display: inline-flex;
  min-width: 44px;
  min-height: 44px;
  align-items: center;
  justify-content: center;
}

@media (max-width: 1040px) {
  .theme-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .theme-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }

  .theme-card:last-child:nth-child(odd) {
    grid-column: 1 / -1;
  }

  .theme-preview {
    height: 68px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .theme-card {
    transition: none;
  }
}
</style>
