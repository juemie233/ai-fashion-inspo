<script setup lang="ts">
/** 采集历史公共卡片：任务类型历史列表 + 结果面板插槽。
 *
 * 抖音 f2 / 小红书 Spider_XHS 等任务队列型采集历史共用，避免两套卡片重复
 * 维护「总数/进行中提示/刷新/分页/TaskList 事件接线」。
 */

import TaskList from '@/components/task/TaskList.vue'
import type { UnifiedTask } from '@/types/task'

defineProps<{
  title: string
  tasks: UnifiedTask[]
  loading: boolean
  total: number
  page: number
  pageSize: number
  hasActive: boolean
  emptyText: string
  canViewResults?: (task: UnifiedTask) => boolean
}>()

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'cancel', task: UnifiedTask): void
  (e: 'delete', task: UnifiedTask): void
  (e: 'pause', task: UnifiedTask): void
  (e: 'resume', task: UnifiedTask): void
  (e: 'results', task: UnifiedTask): void
  (e: 'page-change', page: number): void
}>()
</script>

<template>
  <a-card :title="title" size="small" style="margin-bottom: 16px">
    <template #extra>
      <a-space align="center" size="small">
        <span style="font-size: 12px; color: var(--ink-2)">
          共 <b>{{ total }}</b> 条{{ hasActive ? ' · 有任务进行中' : '' }}
        </span>
        <a-button size="mini" :loading="loading" @click="emit('refresh')">刷新</a-button>
      </a-space>
    </template>

    <TaskList
      v-if="tasks.length"
      :tasks="tasks"
      :loading="loading"
      :can-view-results="canViewResults"
      @cancel="(task) => emit('cancel', task)"
      @delete="(task) => emit('delete', task)"
      @pause="(task) => emit('pause', task)"
      @resume="(task) => emit('resume', task)"
      @results="(task) => emit('results', task)"
    />

    <a-empty v-else :description="emptyText" />

    <slot name="results" />

    <a-pagination
      v-if="pageSize > 0 && total > pageSize"
      style="margin-top: 12px; justify-content: flex-end"
      :current="page"
      :page-size="pageSize"
      :total="total"
      @change="(page: number) => emit('page-change', page)"
    />
  </a-card>
</template>
