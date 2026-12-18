<script setup lang="ts">
/** 采集任务历史：工具栏（统计/筛选/排序/重试/清空）+ 任务表格 + 空状态。
 *  底部保留 extra 插槽，供父级注入日志查看器/漏斗弹窗/结果预览面板（保持原卡片内布局）。 */

import type { ScraperTask } from '@/types/scraper'
import { SOURCE_TYPE_LABELS } from '@/utils/sourceLabel'

defineProps<{
  tasks: ScraperTask[]
  columns: any[]
  expandedRowRender: any
  stats: { total: number; completed: number; failed: number; rate: number }
  hasFailed: boolean
  retrying: boolean
  clearing: boolean
  filterPlatform: string
  filterStatus: string
  sort: string
  page: number
  pageSize: number
  total: number
}>()

const emit = defineEmits<{
  (e: 'update:filterPlatform', v: string): void
  (e: 'update:filterStatus', v: string): void
  (e: 'update:sort', v: string): void
  (e: 'filter-change'): void
  (e: 'sort-change'): void
  (e: 'page-change', page: number): void
  (e: 'retry-failed'): void
  (e: 'clear-all'): void
}>()

/** 采集平台筛选选项（文案由 sourceLabel.ts 单一来源生成） */
const PLATFORM_KEYS = ['xiaohongshu', 'douyin', 'browser_extension'] as const
const platformOptions = [
  { label: '全部平台', value: '' },
  ...PLATFORM_KEYS.map((k) => ({ label: SOURCE_TYPE_LABELS[k], value: k })),
]

const filterOptions = [
  { label: '全部状态', value: '' },
  { label: '运行中', value: 'running' },
  { label: '成功', value: 'completed' },
  { label: '失败', value: 'failed' },
]

const sortOptions = [
  { label: '最新', value: 'newest' },
  { label: '最早', value: 'oldest' },
  { label: '发现最多', value: 'most_found' },
  { label: '新增最多', value: 'most_added' },
]

const guideSteps = [
  '在上方输入关键词，选择平台',
  '点击「开始采集」创建任务',
  '完成后可在素材库中查看结果',
]

function onFilterPlatformChange(v: unknown) {
  emit('update:filterPlatform', (v as string) ?? '')
  emit('filter-change')
}

function onFilterStatusChange(v: unknown) {
  emit('update:filterStatus', (v as string) ?? '')
  emit('filter-change')
}

function onSortChange(v: unknown) {
  emit('update:sort', (v as string) ?? '')
  emit('sort-change')
}

function onPageChange(page: number) {
  emit('page-change', page)
}
</script>

<template>
  <a-card title="CDP 采集历史（浏览器搜索 / 博主页）" size="small">
    <template #extra>
      <a-space align="center" size="small">
        <span v-if="stats.total > 0" style="font-size: 12px; color: var(--ink-2)"
          >共 <b>{{ stats.total }}</b> · 成功
          <b style="color: var(--pine)">{{ stats.completed }}</b> · 失败
          <b style="color: var(--seal)">{{ stats.failed }}</b> · {{ stats.rate }}%</span
        >
        <a-select
          :model-value="filterPlatform"
          :options="platformOptions"
          size="mini"
          style="width: 110px"
          @change="onFilterPlatformChange"
        />
        <a-select
          :model-value="filterStatus"
          :options="filterOptions"
          size="mini"
          style="width: 100px"
          @change="onFilterStatusChange"
        />
        <a-select
          :model-value="sort"
          :options="sortOptions"
          size="mini"
          style="width: 100px"
          @change="onSortChange"
        />
        <a-button
          v-if="hasFailed"
          size="mini"
          type="outline"
          status="warning"
          :loading="retrying"
          @click="emit('retry-failed')"
          >重试失败</a-button
        >
        <a-popconfirm content="确定清空所有任务记录？" @ok="emit('clear-all')">
          <a-button size="mini" :loading="clearing" type="outline" status="danger">清空</a-button>
        </a-popconfirm>
      </a-space>
    </template>

    <a-table
      v-if="tasks.length"
      :columns="columns"
      :data="tasks"
      :bordered="false"
      :expanded-row-render="expandedRowRender"
      :row-key="(r: ScraperTask) => String(r.id)"
      size="small"
      :pagination="false"
    />

    <a-empty v-else description="暂无采集任务">
      <template #description>
        <div style="max-width: 420px; margin: 0 auto; text-align: left">
          <div
            v-for="(s, i) in guideSteps"
            :key="i"
            style="
              display: flex;
              align-items: center;
              gap: 10px;
              padding: 8px 0;
              color: var(--ink-2);
              font-size: 14px;
            "
          >
            <span
              style="
                width: 24px;
                height: 24px;
                border-radius: 50%;
                background: var(--pine-fill);
                color: #fff;
                font-size: 12px;
                font-weight: bold;
                display: flex;
                align-items: center;
                justify-content: center;
                flex-shrink: 0;
              "
              >{{ i + 1 }}</span
            >
            <span>{{ s }}</span>
          </div>
          <div
            style="
              margin-top: 16px;
              padding: 10px;
              background: var(--pine-soft);
              border-radius: var(--radius-sm);
              color: var(--ink-2);
              font-size: 12px;
            "
          >
            提示：小红书和抖音反爬严格，推荐使用<b>浏览器插件</b>一键抓取。
          </div>
        </div>
      </template>
    </a-empty>

    <a-pagination
      v-if="total > pageSize"
      style="margin-top: 12px; justify-content: flex-end"
      :current="page"
      :page-size="pageSize"
      :total="total"
      @change="onPageChange"
    />

    <slot name="extra" />
  </a-card>
</template>
