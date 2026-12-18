<script setup lang="ts">
/**
 * 通用素材网格浏览器：网格/多选/悬停大图预览/排序密度/加载更多/跳详情。
 *
 * 数据由父组件加载并通过 props 传入（本组件不负责请求）；卡片操作按钮（如翻案/移除）
 * 与批量操作栏通过 slot 注入，供「标签素材网格」「质量审核未通过素材」等场景复用，
 * 避免重复实现网格交互（跳详情、悬停大图预览、多选、密度切换、加载更多）。
 */

import { computed, ref } from 'vue'
import { getFileUrl } from '@/api/inspirations'
import HoverImagePreview from '@/components/common/HoverImagePreview.vue'
import LoadMoreBar from '@/components/common/LoadMoreBar.vue'

/** 网格条目：id/缩略图/原图/媒体类型为通用字段，其余字段原样透传（如 quality_reason） */
export interface GridBrowserItem {
  id: string
  file_path?: string | null
  thumbnail_path?: string | null
  media_type?: string
  [key: string]: unknown
  /** 结构化拒绝原因码（审核面板用于展示中文标签） */
  quality_reason_code?: string | null
  /** 质量审核状态（误判反馈弹窗据此决定默认翻转方向） */
  quality_status?: string | null
}

export type GridDensity = 'compact' | 'standard'

const props = withDefaults(
  defineProps<{
    items: GridBrowserItem[]
    total: number
    loading: boolean
    /** 密度（紧凑 4 列 / 标准 3 列），v-model 由父组件持有并持久化 */
    density?: GridDensity
    /** 排序值；showSort 为 true 时展示排序下拉 */
    sort?: string
    sortOptions?: { label: string; value: string }[]
    showSort?: boolean
    /** 空列表占位文案 */
    emptyText?: string
  }>(),
  {
    density: 'compact',
    sort: '',
    sortOptions: () => [],
    showSort: false,
    emptyText: '暂无素材',
  },
)

const emit = defineEmits<{
  (e: 'update:density', v: GridDensity): void
  (e: 'update:sort', v: string): void
  (e: 'load-more'): void
  (e: 'open-detail', item: GridBrowserItem): void
}>()

// ===== 多选 =====
const selectedIds = ref<Set<string>>(new Set())
const selectedCount = computed(() => selectedIds.value.size)
const allVisibleSelected = computed(
  () => props.items.length > 0 && props.items.every((i) => selectedIds.value.has(i.id)),
)

function toggleSelect(id: string) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

function toggleSelectAll() {
  selectedIds.value = allVisibleSelected.value ? new Set() : new Set(props.items.map((i) => i.id))
}

function clearSelection() {
  selectedIds.value = new Set()
}

/** 清除选中集中某个 id（父组件单条移除素材后调用，避免计数残留） */
function removeSelectedId(id: string) {
  if (!selectedIds.value.has(id)) return
  const next = new Set(selectedIds.value)
  next.delete(id)
  selectedIds.value = next
}

defineExpose({ clearSelection, removeSelectedId })

/** 缩略图 URL（无缩略图时回退到原图） */
function fileUrl(item: GridBrowserItem): string {
  return getFileUrl(item.thumbnail_path || item.file_path || '')
}

/** 悬停预览用大图路径：视频素材回退首帧缩略图，图片用原图保证清晰（由 HoverImagePreview 组件驱动） */
function previewPath(item: GridBrowserItem): string {
  if (item.media_type === 'video') return item.thumbnail_path || item.file_path || ''
  return item.file_path || item.thumbnail_path || ''
}
</script>

<template>
  <div class="grid-browser">
    <!-- 头部：左侧标题（slot）+ 排序 + 密度 -->
    <div class="grid-header">
      <div class="grid-header-left"><slot name="header-left" /></div>
      <a-space size="small" :wrap="false">
        <a-select
          v-if="showSort"
          :model-value="sort"
          :options="sortOptions"
          size="mini"
          style="width: 90px"
          @change="(v: unknown) => emit('update:sort', String(v))"
        />
        <a-button-group size="mini">
          <a-button
            :type="density === 'compact' ? 'primary' : 'outline'"
            @click="emit('update:density', 'compact')"
            >⊞</a-button
          >
          <a-button
            :type="density === 'standard' ? 'primary' : 'outline'"
            @click="emit('update:density', 'standard')"
            >⊟</a-button
          >
        </a-button-group>
      </a-space>
    </div>

    <!-- 批量操作栏（有选中后出现，操作按钮由父组件通过 slot 注入） -->
    <div v-if="selectedCount > 0" class="batch-bar">
      <slot
        name="batch-actions"
        :ids="[...selectedIds]"
        :count="selectedCount"
        :clear="clearSelection"
        :all-selected="allVisibleSelected"
        :toggle-all="toggleSelectAll"
      />
    </div>

    <a-spin :loading="loading">
      <div v-if="items.length === 0 && !loading" class="grid-empty">{{ emptyText }}</div>
      <div v-else :class="['image-grid', 'density-' + density]">
        <div
          v-for="item in items"
          :key="item.id"
          class="image-card"
          :class="{ 'is-selected': selectedIds.has(item.id) }"
          @click="emit('open-detail', item)"
        >
          <!-- 图片区域：干净展示，悬停停留弹出大图预览（HoverImagePreview 通用组件驱动） -->
          <HoverImagePreview class="image-wrap" :large-src="getFileUrl(previewPath(item))">
            <video
              v-if="item.media_type === 'video' && !item.thumbnail_path"
              :src="getFileUrl(item.file_path || '')"
              muted
              playsinline
              preload="metadata"
            />
            <img
              v-else-if="item.thumbnail_path || item.file_path"
              :src="fileUrl(item)"
              :alt="item.id"
              loading="lazy"
            />
            <div v-else class="no-preview">无预览</div>

            <!-- 卡片附加展示（父组件按需注入，如审核原因覆盖条） -->
            <slot name="card-extra" :item="item" />

            <!-- 选中遮罩 -->
            <div v-if="selectedIds.has(item.id)" class="card-selected-mask" />
          </HoverImagePreview>

          <!-- 操作按钮区：多选勾选 + 父组件注入的操作按钮，独立显示在图片下方（常显） -->
          <div class="card-actions" @click.stop>
            <a-checkbox
              class="card-checkbox"
              :model-value="selectedIds.has(item.id)"
              @change="toggleSelect(item.id)"
            />
            <slot name="card-actions" :item="item" />
          </div>
        </div>
      </div>

      <LoadMoreBar
        :loading="loading"
        :loaded="items.length"
        :total="total"
        @load-more="emit('load-more')"
      />
    </a-spin>
  </div>
</template>

<style scoped>
.grid-header {
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
  position: sticky;
  top: 0;
  background: var(--sheet);
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.grid-header-left {
  display: flex;
  align-items: center;
  min-width: 0;
  flex: 1;
}

.grid-empty {
  color: var(--ink-3);
  text-align: center;
  padding: 60px 20px;
  font-size: 14px;
}

.batch-bar {
  display: flex;
  align-items: center;
  padding: 6px 10px;
  margin-bottom: 10px;
  background: var(--info-soft);
  border: 1px solid var(--info-border);
  border-radius: var(--radius-sm);
  gap: 8px;
  flex-wrap: wrap;
}

.image-grid {
  display: grid;
}
.image-grid.density-compact {
  grid-template-columns: repeat(4, 1fr);
  gap: 6px;
}
.image-grid.density-standard {
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
}

.image-card {
  position: relative;
  cursor: pointer;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  border: 1px solid var(--line);
  padding: 3px;
}

/* 图片区域：相对定位容器，覆盖元素（勾选/原因/选中遮罩）以此为基准 */
.image-wrap {
  position: relative;
  overflow: hidden;
  border-radius: var(--radius-sm);
}

/* 图片/视频：中图网格展示；大图浏览由「悬停快速预览」浮层承担 */
.image-wrap img,
.image-wrap video {
  width: 100%;
  aspect-ratio: 2/3;
  object-fit: cover;
  border-radius: var(--radius-sm);
  display: block;
}

.no-preview {
  width: 100%;
  aspect-ratio: 2/3;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--ink-3);
  font-size: 12px;
}

/* 多选勾选：与操作按钮一起常显在图片下方按钮区 */
.card-checkbox {
  background: var(--glass);
  border-radius: var(--radius-sm);
  padding: 2px;
}

/* 操作按钮：独立显示在图片下方（常显，不覆盖图片） */
.card-actions {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 6px;
  padding: 4px 2px 2px;
}

/* 选中遮罩（仅覆盖图片区域） */
.card-selected-mask {
  position: absolute;
  inset: 0;
  border: 2px solid var(--pine);
  background: rgba(59, 130, 246, 0.15);
  border-radius: var(--radius-sm);
  pointer-events: none;
  z-index: 1;
}

/* 悬停大图预览由通用组件 HoverImagePreview 承担（fixed 浮层样式在组件内） */

@media (max-width: 900px) {
  .image-grid {
    grid-template-columns: repeat(3, 1fr);
  }
}
</style>
