<script setup lang="ts">
import AppAction from "@/components/ui/AppAction.vue";

defineProps<{
  open: boolean;
  maxSelections: number;
  localMaxSelections: number;
  hasSelectedAccount: boolean;
}>();

const emit = defineEmits<{
  close: [];
}>();
</script>

<template>
  <section
    v-show="open"
    id="remote-search-cap"
    class="remote-search-cap"
    role="note"
  >
    <header class="remote-search-cap-head">
      <h2>远程搜索能匹配到什么</h2>
      <AppAction
        class="text-action"
        type="button"
        @click="emit('close')"
      >
        收起
      </AppAction>
    </header>
    <p class="remote-search-cap-lead">
      与本机走同一套索引：分页、总数，会话与类型过滤都在。下面几样这一端答不出，界面上因此也不给。
    </p>
    <ul class="remote-search-cap-list">
      <li>
        <span class="remote-search-cap-what">不能按最旧时间排</span>
        <span class="remote-search-cap-why">要远端服务端支持，并升一次记录模型</span>
      </li>
      <li>
        <span class="remote-search-cap-what">没有发送人名录</span>
        <span class="remote-search-cap-why">远端没有那个端点</span>
      </li>
      <li>
        <span class="remote-search-cap-what">文件不分 文稿／表格，也搜不到文件名</span>
        <span class="remote-search-cap-why">远端只送 blob 标识，归档里没有文件名</span>
      </li>
      <li>
        <span class="remote-search-cap-what">
          会话最多同时选 {{ maxSelections }} 个
        </span>
        <span class="remote-search-cap-why">
          本机能选 {{ localMaxSelections }} 个；这一端的多选是按值扇出成几次跨境请求，每多一个值就多一次往返
        </span>
      </li>
      <li>
        <span class="remote-search-cap-what">会话名录只按子串匹配</span>
        <span class="remote-search-cap-why">
          本机搜「示软」也能找到「示例软件」，这一端不行——那要改远端两套实现
        </span>
      </li>
    </ul>
    <p
      v-if="hasSelectedAccount"
      class="remote-search-cap-foot"
    >
      搜索只在左上角当前选中账号的记录里进行。
    </p>
  </section>
</template>
