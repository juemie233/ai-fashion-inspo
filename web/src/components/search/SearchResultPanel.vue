<script setup lang="ts">
/** 搜索结果面板：结果统计、复制链接、向量搜索横幅、排序/密度、结果网格与分页。 */

import { computed } from 'vue'
import MasonryGrid from '@/components/inspiration/MasonryGrid.vue'
import type { InspirationOut } from '@/api/inspirations'
import type { GridDensity } from '@/constants/gridDensity'

const props = defineProps<{
  /** 筛选面板是否可见 */
  filterVisible: boolean
  /** 结果总数 */
  total: number
  /** 搜索执行中 */
  searching: boolean
  /** 当前关键词 */
  keyword: string
  /** 已选标签数量 */
  selectedTagCount: number
  /** 排除标签数量 */
  excludedTagCount: number
  /** 标签组合逻辑 */
  combineMode: 'AND' | 'OR'
  /** 结果列表 */
  results: InspirationOut[]
  /** 卡片密度 */
  density: GridDensity
  /** 向量搜索模式 */
  vectorMode: 'none' | 'semantic' | 'image'
  /** 向量搜索查询描述 */
  vectorQueryLabel: string
  /** 以图搜图预览图 URL */
  imagePreviewUrl: string | null
  /** 向量结果卡片角标映射 */
  vectorBadges?: Record<string, string>
  /** 排序选项 */
  sortOptions: Array<{ label: string; value: string }>
  /** 当前排序 */
  sortMode: string
  /** 当前页码 */
  currentPage: number
  /** 总页数 */
  totalPages: number
  /** 每页数量 */
  pageSize: number
}>()

const emit = defineEmits<{
  (e: 'update:filterVisible', value: boolean): void
  (e: 'update:density', value: GridDensity): void
  (e: 'update:sortMode', value: string): void
  (e: 'copyLink'): void
  (e: 'exitVector'): void
  (e: 'delete', id: string): void
  (e: 'toggleFavorite', id: string): void
  (e: 'rate', id: string, value: number): void
  /** 分页翻页（携带目标页码，由父级执行搜索） */
  (e: 'search', page: number): void
  (e: 'update:pageSize', value: number): void
  /** 排序变更（用于立即重新搜索） */
  (e: 'sortChange'): void
}>()

/** 筛选面板可见性（展开/收起切换） */
const filterVisibleModel = computed({
  get: () => props.filterVisible,
  set: (v: boolean) => emit('update:filterVisible', v),
})

/** 卡片密度 */
const densityModel = computed({
  get: () => props.density,
  set: (v: GridDensity) => emit('update:density', v),
})

/** 排序模式（变更即触发重新搜索） */
const sortModeModel = computed({
  get: () => props.sortMode,
  set: (v: string) => {
    emit('update:sortMode', v)
    emit('sortChange')
  },
})
</script>

<template>
  <main class="result-panel">
    <a-card size="small" :bordered="true">
      <!-- Arco 卡片无整段 header 插槽，头部工具栏整体放入 #title 插槽，配合 :deep 放开固定高度与单行省略 -->
      <template #title>
        <div class="result-header-row">
          <span v-if="!filterVisible">
            <a-button size="mini" type="secondary" @click="filterVisibleModel = true">
              展开筛选
            </a-button>
          </span>
          <span v-if="total > 0" class="result-count">
            找到 <strong>{{ total }}</strong> 条结果
          </span>
          <span v-else-if="!searching" style="color: var(--ink-3)">
            {{
              keyword || selectedTagCount > 0
                ? '未找到匹配结果，请尝试放宽筛选条件'
                : '输入关键词或选择标签开始搜索'
            }}
          </span>
          <span style="flex: 1" />
          <a-button size="mini" @click="emit('copyLink')">复制搜索链接</a-button>
          <!-- 向量搜索横幅 -->
          <span v-if="vectorMode !== 'none'" class="vector-mode-banner">
            <template v-if="vectorMode === 'semantic'">语义搜索</template>
            <template v-else>以图搜图</template>「{{ vectorQueryLabel }}」
            <img
              v-if="imagePreviewUrl"
              :src="imagePreviewUrl"
              class="vector-query-thumb"
              alt="搜索图"
            />
            <a-button size="mini" type="text" @click="emit('exitVector')">返回普通搜索</a-button>
          </span>
          <!-- 向量搜索固定取前 50 条提示 -->
          <span v-if="vectorMode !== 'none'" class="vector-limit-hint"
            >仅显示前 50 条最相似结果</span
          >
          <!-- 排序 + 密度（向量搜索时不显示排序） -->
          <template v-if="vectorMode === 'none'">
            <a-select
              v-model="sortModeModel"
              :options="sortOptions"
              size="mini"
              style="width: 110px"
            />
          </template>
          <a-button-group size="mini">
            <a-button
              :type="density === 'compact' ? 'primary' : 'secondary'"
              @click="densityModel = 'compact'"
              >紧凑</a-button
            >
            <a-button
              :type="density === 'standard' ? 'primary' : 'secondary'"
              @click="densityModel = 'standard'"
              >标准</a-button
            >
            <a-button
              :type="density === 'comfortable' ? 'primary' : 'secondary'"
              @click="densityModel = 'comfortable'"
              >宽松</a-button
            >
          </a-button-group>
        </div>
      </template>

      <!-- 无结果诊断 -->
      <div
        v-if="total === 0 && !searching && (selectedTagCount > 0 || keyword)"
        class="no-result-hint"
      >
        <a-alert type="info" style="margin-bottom: 12px">
          <template #title>未找到匹配结果，建议尝试：</template>
          <ul style="margin: 4px 0; padding-left: 16px; font-size: 12px">
            <li v-if="combineMode === 'AND' && selectedTagCount > 1">
              将「全部匹配」切换为「任意匹配」模式
            </li>
            <li v-if="selectedTagCount > 1">减少已选标签数量</li>
            <li v-if="excludedTagCount > 0">减少排除标签</li>
            <li>检查关键词拼写或尝试更宽泛的词语</li>
          </ul>
        </a-alert>
      </div>

      <!-- 不开启悬停大图预览（hover-zoom）：预览层是「指针穿透」的居中大图，会盖住卡片右上角
           的悬浮操作层（含五星评分）；点星星时点击穿透到卡片 → 打开详情页，表现为「选不了评分」。
           素材库的同类预览也只在质量审核（AI 筛选）场景开启，这里保持一致（默认关闭）。 -->
      <MasonryGrid
        :items="results"
        :loading="searching"
        :density="density"
        :badges="vectorMode !== 'none' ? vectorBadges : undefined"
        @delete="emit('delete', $event)"
        @toggle-favorite="emit('toggleFavorite', $event)"
        @rate="(id: string, v: number) => emit('rate', id, v)"
      />

      <!-- 分页（向量搜索不翻页）：
           页码变更触发 emit('search', page)；
           每页数量变更由父级在 update:pageSize 中处理回第一页并重新搜索，
           :auto-adjust="false" 避免改页大小时额外触发 change 造成双重搜索 -->
      <div v-if="totalPages > 1 && vectorMode === 'none'" class="pagination-wrapper">
        <a-pagination
          :total="total"
          :current="currentPage"
          :page-size="pageSize"
          :auto-adjust="false"
          show-page-size
          :page-size-options="[25, 50, 100]"
          @change="(p: number) => emit('search', p)"
          @page-size-change="(s: number) => emit('update:pageSize', s)"
        />
      </div>
    </a-card>
  </main>
</template>

<style scoped>
/* Arco 卡片头部默认固定高度 + 单行省略，结果栏工具栏需要自适应高度与正常换行 */
:deep(.arco-card-header) {
  height: auto;
  min-height: 40px;
}
:deep(.arco-card-header-title) {
  white-space: normal;
  overflow: visible;
}

.result-panel {
  flex: 1;
  min-width: 0;
}

.result-header-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.result-count {
  color: var(--ink-2);
  font-size: 14px;
}

.vector-mode-banner {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--violet);
  background: var(--violet-soft);
  border: 1px solid var(--violet-border);
  border-radius: var(--radius-sm);
  padding: 4px 10px;
}

.vector-query-thumb {
  width: 32px;
  height: 40px;
  object-fit: cover;
  border-radius: var(--radius-sm);
  border: 1px solid var(--line);
}

.vector-limit-hint {
  font-size: 12px;
  color: var(--ink-3);
}

.pagination-wrapper {
  display: flex;
  justify-content: center;
  padding: 24px 0;
}

/* ── 印样台：结果区顶部是一条书眉，计数用老式数字 ── */
.result-panel {
  min-width: 0;
}

.result-header-row {
  align-items: baseline;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 14px;
}

.result-count {
  font-family: var(--font-numeric);
  font-variant-numeric: tabular-nums lining-nums;
  font-size: 15px;
  color: var(--ink-2);
}

.no-result-hint {
  border: 1px dashed var(--line-strong);
  background: var(--sheet);
  border-radius: 0;
}

/* 结果分页在 900 以下允许换行；375 隐藏每页条数选择，避免横向溢出 */
@media (max-width: 900px) {
  .pagination-wrapper {
    display: flex;
    justify-content: center;
    max-width: 100%;
  }

  .pagination-wrapper :deep(.arco-pagination) {
    display: flex !important;
    flex-wrap: wrap !important;
    justify-content: center;
    width: 100% !important;
    row-gap: 8px;
  }

  .pagination-wrapper :deep(.arco-pagination-list) {
    flex-wrap: wrap !important;
    justify-content: center !important;
    width: 100% !important;
    min-width: 0 !important;
  }
}

@media (max-width: 767px) {
  .pagination-wrapper :deep(.arco-pagination-options) {
    display: none;
  }
}

/* 375：结果分页同样只保留 上一页 / 当前页 / 下一页 */
@media (max-width: 767px) {
  .pagination-wrapper
    :deep(
      .arco-pagination-item:not(.arco-pagination-item-prev):not(.arco-pagination-item-next):not(
          .arco-pagination-item-active
        ):not(.arco-pagination-item-jumper)
    ) {
    display: none !important;
  }

  .pagination-wrapper :deep(.arco-pagination-options),
  .pagination-wrapper :deep(.arco-pagination-total) {
    display: none !important;
  }
}
</style>
