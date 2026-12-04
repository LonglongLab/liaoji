<script setup lang="ts">
import { computed } from "vue";

import type { UpdateDownloadProgress } from "@/api/archiveApi";
import { describeUpdateDownload } from "@/lib/updateDownloadProgress";

const props = withDefaults(
  defineProps<{
    progress: UpdateDownloadProgress | null | undefined;
    version?: string | null;
    compact?: boolean;
    barTestId?: string | null;
  }>(),
  {
    version: null,
    compact: false,
    barTestId: null,
  },
);

const view = computed(() => describeUpdateDownload(props.progress, props.version));
const barLabel = computed(() => {
  const target = props.progress?.version ?? props.version;
  return target ? `正在下载新版本 ${target}` : "正在下载新版本";
});
const hasMeta = computed(() => view.value.bytesText !== null || view.value.networkText !== null);
</script>

<template>
  <div
    class="update-dl"
    :class="{ 'is-compact': compact }"
  >
    <div class="update-dl-head">
      <span
        class="update-dl-phase"
        :class="{ 'is-stalled': view.stalled && !view.determinate }"
      >{{ view.phaseLabel }}</span>
      <strong
        v-if="view.percent !== null"
        class="update-dl-percent"
        :class="{ 'is-stalled': view.stalled }"
        data-testid="update-download-percent"
      >{{ view.percent }}%</strong>
    </div>
    <span
      class="update-dl-track"
      role="progressbar"
      :aria-label="barLabel"
      :aria-valuemin="view.determinate ? 0 : undefined"
      :aria-valuemax="view.determinate ? 100 : undefined"
      :aria-valuenow="view.percent ?? undefined"
      :aria-valuetext="view.ariaValueText"
      :data-testid="barTestId ?? undefined"
    >
      <i
        class="update-dl-fill"
        :class="{
          'is-indeterminate': !view.determinate,
          'is-stalled': view.stalled,
        }"
        :style="view.determinate && view.percent !== null ? { width: `${String(view.percent)}%` } : undefined"
      />
    </span>
    <div
      v-if="hasMeta"
      class="update-dl-meta"
    >
      <span
        v-if="view.bytesText !== null"
        data-testid="update-download-bytes"
      >{{ view.bytesText }}</span>
      <span
        v-if="view.networkText !== null"
        :class="{ 'update-dl-slow': view.stalled }"
        data-testid="update-download-network"
      >{{ view.networkText }}</span>
    </div>
  </div>
</template>
