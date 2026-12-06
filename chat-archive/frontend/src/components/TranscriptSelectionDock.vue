<script setup lang="ts">
/**
 * 多选态的底部操作条（PSU-2.168）。
 *
 * 形状照 PC 版微信：图标在上、文字在下、居中一排，退出的 ✕ 单独靠右，不可用的
 * 直接灰掉（微信里没选到图片时「保存」就是灰的）。**顶栏不参与**——微信多选时
 * 顶栏原样不动，所以「已选 N 条」跟着「导出」按钮走，不挤进标题。
 *
 * 微信那一排到我们这儿的取舍（原型 `designs/merge-export/index.html`）：
 * 「逐条转发」「收藏」没有对应；「合并转发」就是这里的「导出」；
 * **「删除」不能有**——这是只读归档，给这个口本身就是错的。
 */
import { Copy, Download, Image, Link2, Sparkles, UnfoldVertical, X } from "@lucide/vue";

withDefaults(
  defineProps<{
    count: number;
    /** 选中的消息里有没有能存出来的附件；没有就让「保存媒体」灰着。 */
    hasMedia: boolean;
    /** 正在生成文件：按钮全灰，避免点两下导出两份。 */
    busy?: boolean;
    /**
     * 「分享」出不出现（PSU-2.182）。由能力清单派生：这一端没有分享这件事就不出现；
     * 本机没配对远端时照样出现，点开再说明（「暂时未配置」不藏）。
     */
    canShare?: boolean;
    /** 批量保存原图/视频能力就绪后才展示该按钮（PSU-2.275）。 */
    showSaveMedia?: boolean;
  }>(),
  { busy: false, canShare: false, showSaveMedia: false },
);

const emit = defineEmits<{
  export: [];
  share: [];
  "copy-ai": [];
  copy: [];
  "save-media": [];
  range: [];
  exit: [];
}>();
</script>

<template>
  <div class="selection-dock-host">
    <div
      class="selection-dock"
      role="toolbar"
      aria-label="已选消息的操作"
    >
    <!-- 快捷键就近说一句（交互第二版）：拉框、Shift 连选都是看不见的手势。 -->
    <p
      class="selection-keys"
      aria-hidden="true"
    >
      <kbd>Shift</kbd> 连选 · 拉框多选 · <kbd>Esc</kbd> 退出
    </p>
    <div class="selection-actions">
      <button
        data-feedback-action="导出所选"
        type="button"
        class="selection-action is-primary"
        :disabled="count === 0 || busy"
        @click="emit('export')"
      >
        <Download aria-hidden="true" />
        <span>{{ count === 0 ? "导出" : `导出 ${count} 条` }}</span>
      </button>

      <button
        v-if="canShare"
        data-feedback-action="分享所选"
        type="button"
        class="selection-action"
        :disabled="count === 0 || busy"
        @click="emit('share')"
      >
        <Link2 aria-hidden="true" />
        <span>分享</span>
      </button>

      <button
        data-feedback-action="复制给 AI"
        data-testid="copy-ai-btn"
        type="button"
        class="selection-action"
        :disabled="count === 0 || busy"
        @click="emit('copy-ai')"
      >
        <Sparkles aria-hidden="true" />
        <span>复制给 AI</span>
      </button>

      <button
        data-feedback-action="复制所选"
        type="button"
        class="selection-action"
        :disabled="count === 0 || busy"
        @click="emit('copy')"
      >
        <Copy aria-hidden="true" />
        <span>复制</span>
      </button>

      <!-- 2.171 之前恒灰：它有明确的禁用态语义（这批里没有可保存的媒体），
           不是一个点了没反应的假入口。 -->
      <button
        v-if="showSaveMedia"
        data-feedback-action="保存媒体"
        type="button"
        class="selection-action"
        :disabled="!hasMedia || busy"
        @click="emit('save-media')"
      >
        <Image aria-hidden="true" />
        <span>保存媒体</span>
      </button>

      <span
        class="selection-divider"
        aria-hidden="true"
      />

      <!-- 微信没有这一项，是我们加的：归档常要整段导出，一条条点不现实。 -->
      <button
        data-feedback-action="选到这里"
        type="button"
        class="selection-action"
        :disabled="count < 2 || busy"
        :title="count < 2 ? '先选首尾两条消息，再点此补选中间全部' : '补选当前首尾之间的全部消息'"
        :aria-label="count < 2 ? '选到这里（需先选择至少 2 条消息）' : '选到这里，补选首尾之间的全部消息'"
        @click="emit('range')"
      >
        <UnfoldVertical aria-hidden="true" />
        <span>选到这里</span>
      </button>
    </div>

    <button
      data-feedback-action="退出多选"
      type="button"
      class="selection-close"
      aria-label="退出多选"
      :disabled="busy"
      @click="emit('exit')"
    >
      <X aria-hidden="true" />
    </button>
    </div>
  </div>
</template>

<style scoped>
.selection-dock-host {
  container-type: inline-size;
}

.selection-dock {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 8px 52px;
  border-top: 1px solid var(--rule-soft);
  background: var(--surface-pop);
}

.selection-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}

.selection-keys {
  position: absolute;
  top: 50%;
  left: 14px;
  margin: 0;
  color: var(--ink-faint);
  font-size: 12px;
  transform: translateY(-50%);
}

.selection-keys kbd {
  padding: 0 4px;
  border: 1px solid var(--rule);
  border-bottom-width: 2px;
  border-radius: 4px;
  background: var(--surface);
  font: 12px ui-monospace, Consolas, monospace;
}

/* 按实际操作条宽度让位：加入「复制给 AI」后 6～7 个居中按钮在 1120px 桌面视口
   （转录区约 730px）会与左侧快捷键提示碰撞，因此用容器查询按真实宽度收起提示。 */
@container (width < 940px) {
  .selection-keys {
    display: none;
  }
}

.selection-action {
  display: flex;
  min-width: 62px;
  flex-direction: column;
  flex-shrink: 0;
  align-items: center;
  gap: 4px;
  padding: 6px 6px 4px;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--ink-soft);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}

.selection-action:hover:not(:disabled) {
  background: var(--surface-sunken);
}

.selection-action.is-primary {
  color: var(--accent-solid);
  font-weight: 600;
}

.selection-action:disabled {
  cursor: not-allowed;
  opacity: 0.38;
}

.selection-action svg,
.selection-close svg {
  width: 21px;
  height: 21px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.6;
}

.selection-divider {
  width: 1px;
  height: 26px;
  flex-shrink: 0;
  margin: 0 4px;
  background: var(--rule-soft);
}

.selection-close {
  position: absolute;
  top: 50%;
  right: 6px;
  display: grid;
  width: 44px;
  height: 44px;
  padding: 0;
  border: 0;
  border-radius: var(--radius-btn);
  background: none;
  color: var(--ink-faint);
  cursor: pointer;
  place-items: center;
  transform: translateY(-50%);
}

.selection-close svg {
  width: 17px;
  height: 17px;
}

.selection-close:hover:not(:disabled) {
  background: var(--surface-sunken);
}

.selection-close:disabled {
  cursor: not-allowed;
  opacity: 0.38;
}

@container (width < 520px) {
  .selection-dock {
    justify-content: space-between;
    gap: 4px;
    padding: 6px 4px 6px 6px;
  }

  .selection-actions {
    min-width: 0;
    flex: 1;
    justify-content: flex-start;
    gap: 2px;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .selection-action {
    min-width: 52px;
    padding: 5px 4px 3px;
    font-size: 11px;
  }

  .selection-divider {
    margin: 0 2px;
  }

  .selection-close {
    position: static;
    flex: none;
    border-left: 1px solid var(--rule-soft);
    border-radius: 0;
    transform: none;
  }
}
</style>
