<script setup lang="ts">
/** 统计卡片：总素材 / 已成功 / 未分析 / 失败。
 *
 * 口径：`queueStats.analyzed` 是「有过分析日志」的尝试数（含失败素材），不能当成功数；
 * 成功数用 `total - unanalyzed`（与后端 unanalyzed 口径「没有任何成功日志」互补）。
 */

import { computed } from 'vue'
import StatCardGrid from '@/components/common/StatCardGrid.vue'
import type { QueueStats } from '@/types/analysis'

const props = defineProps<{ queueStats: QueueStats }>()

/** 已成功 = 总素材数 - 未分析数（至少 0，容忍后端字段短暂不一致） */
const successCount = computed(() =>
  Math.max(0, props.queueStats.total - props.queueStats.unanalyzed),
)
</script>

<template>
  <StatCardGrid
    :items="[
      { title: '总素材', value: queueStats.total },
      { title: '已成功', value: successCount },
      { title: '未分析', value: queueStats.unanalyzed },
      { title: '失败', value: queueStats.failed },
    ]"
  />
</template>
