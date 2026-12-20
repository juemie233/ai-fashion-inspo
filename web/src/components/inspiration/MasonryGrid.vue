<script setup lang="ts">
/** 瀑布流网格：自适应列数，展示素材卡片列表。
 *
 * 采用「行优先」分列（第 i 个素材放入第 i % 列数 的列），保证视觉顺序
 * 按行从左到右、从上到下，与「最新在前」等时间排序的扫视习惯一致；
 * 列数随密度与视口宽度响应式调整。 */

import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import InspirationCard from './InspirationCard.vue'
import type { InspirationOut } from '@/api/inspirations'
import { DEFAULT_GRID_DENSITY, masonryColumnCount, type GridDensity } from '@/constants/gridDensity'

const props = withDefaults(
  defineProps<{
    items: InspirationOut[]
    loading?: boolean
    density?: GridDensity
    /** 卡片角标映射：素材 id -> 角标文本（如「92% 相似」），用于向量搜索结果 */
    badges?: Record<string, string>
    /** 批量选择模式：显示勾选框，点击卡片切换勾选而非跳转详情 */
    selectable?: boolean
    /** 已勾选的素材 id 集合（选择模式下生效） */
    selectedIds?: ReadonlySet<string>
    /** 空状态提示文案 */
    emptyText?: string
    /** 是否显示悬浮操作按钮（删除/收藏），默认显示 */
    showActions?: boolean
    /** 是否显示收藏按钮（与 showActions 独立，人物/合集详情可只开收藏） */
    showFavorite?: boolean
    /** 是否显示删除按钮（与 showActions 独立，人物详情可按张移入垃圾桶） */
    showDelete?: boolean
    /** 删除前是否用卡片内 popconfirm；false 时由调用方弹公共删除原因框 */
    deleteConfirm?: boolean
    /** 收藏请求中的素材 id：禁用按钮防连点 */
    pendingFavoriteIds?: ReadonlySet<string>
    /** 是否显示卡片五星评分（人物详情「全部」视图只开评分） */
    showRating?: boolean
    /** 悬停放大预览：鼠标停留在素材上超过 2 秒时弹出大图（疑似 AI 页面启用） */
    hoverZoom?: boolean
    /** 显示「浏览详情」按钮：选择模式下点击卡片只能勾选，需单独提供入口跳转详情页 */
    showViewButton?: boolean
    /** 是否显示「提取服饰单品」按钮（博主详情图片卡片） */
    showExtract?: boolean
    /** 定位模式：这些素材 id 高亮（金色描边），列表加载后自动滚动到首个目标 */
    focusedIds?: string[]
    /** 主画廊键盘导航：启用 roving tabindex + 方向键/Home/End/F 快捷键 */
    keyboardNav?: boolean
  }>(),
  {
    loading: false,
    density: DEFAULT_GRID_DENSITY,
    badges: () => ({}),
    selectable: false,
    selectedIds: undefined,
    emptyText: '',
    showActions: false,
    showFavorite: false,
    showDelete: false,
    deleteConfirm: true,
    pendingFavoriteIds: undefined,
    showRating: true,
    hoverZoom: false,
    showViewButton: false,
    showExtract: false,
    focusedIds: () => [],
    keyboardNav: false,
  },
)

const emit = defineEmits<{
  (e: 'delete', id: string): void
  (e: 'toggleFavorite', id: string): void
  (e: 'rate', id: string, value: number): void
  (e: 'approve', id: string): void
  (e: 'toggleSelect', id: string): void
  (e: 'extract', id: string): void
}>()

/** 网格根节点：键盘事件与焦点查询的作用域 */
const gridRef = ref<HTMLElement | null>(null)
/** 当前活动卡片（roving tabindex 的唯一 0 项） */
const activeId = ref<string | null>(null)

// ── 响应式列数：断点统一由 constants/gridDensity 提供 ──

const colCount = ref(4)

function updateColCount() {
  colCount.value = masonryColumnCount(props.density, window.innerWidth)
}

watch(() => props.density, updateColCount)

/** 列表变化后保证活动卡片仍存在；首次加载默认第一张为 Tab 入口 */
watch(
  () => props.items.map((item) => item.id),
  (ids) => {
    if (!props.keyboardNav) return
    if (!activeId.value || !ids.includes(activeId.value)) {
      activeId.value = ids[0] ?? null
    }
  },
  { immediate: true },
)

watch(
  () => props.keyboardNav,
  (enabled) => {
    if (!enabled) {
      activeId.value = null
      return
    }
    if (!activeId.value || !props.items.some((item) => item.id === activeId.value)) {
      activeId.value = props.items[0]?.id ?? null
    }
  },
)

function cellForId(id: string): HTMLElement | null {
  const root = gridRef.value
  if (!root) return null
  for (const cell of root.querySelectorAll<HTMLElement>('.masonry-cell[data-insp-id]')) {
    if (cell.dataset.inspId === id) return cell
  }
  return null
}

function focusCard(id: string) {
  activeId.value = id
  const cell = cellForId(id)
  if (!cell) return
  const hit = cell.querySelector<HTMLElement>('.card-hit')
  hit?.focus({ preventScroll: true })
  if (typeof cell.scrollIntoView === 'function') {
    cell.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
}

function handleGridKeydown(event: KeyboardEvent) {
  if (!props.keyboardNav || event.defaultPrevented) return
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return
  const target = event.target as HTMLElement | null
  if (!target?.closest('.card-hit')) return
  const cell = target.closest<HTMLElement>('.masonry-cell[data-insp-id]')
  const currentId = cell?.dataset.inspId ?? activeId.value
  if (!currentId) return
  const index = props.items.findIndex((item) => item.id === currentId)
  if (index < 0) return

  const key = event.key
  if (key === 'f' || key === 'F') {
    // 批量选择模式 / 未展示收藏入口时不处理快捷键，避免对隐藏操作产生副作用
    if (props.selectable || (!props.showActions && !props.showFavorite)) return
    event.preventDefault()
    emit('toggleFavorite', currentId)
    return
  }

  let nextIndex: number | null = null
  const vertical = key === 'ArrowUp' || key === 'ArrowDown'
  if (key === 'ArrowLeft') nextIndex = index - 1
  else if (key === 'ArrowRight') nextIndex = index + 1
  else if (key === 'ArrowUp') nextIndex = index - colCount.value
  else if (key === 'ArrowDown') nextIndex = index + colCount.value
  else if (key === 'Home') nextIndex = 0
  else if (key === 'End') nextIndex = props.items.length - 1
  if (nextIndex === null) return
  event.preventDefault()
  if (vertical) {
    // 同列没有上一排/下一排时保持原位，不能把越界索引 clamp 到末项导致跨列跳转
    if (nextIndex < 0 || nextIndex >= props.items.length) return
  } else {
    nextIndex = Math.max(0, Math.min(props.items.length - 1, nextIndex))
  }
  const next = props.items[nextIndex]
  if (next) focusCard(next.id)
}

function handleGridFocusIn(event: FocusEvent) {
  if (!props.keyboardNav) return
  const target = event.target as HTMLElement | null
  const cell = target?.closest<HTMLElement>('.masonry-cell[data-insp-id]')
  if (cell?.dataset.inspId) activeId.value = cell.dataset.inspId
}

onMounted(() => {
  updateColCount()
  window.addEventListener('resize', updateColCount)
})

onUnmounted(() => {
  window.removeEventListener('resize', updateColCount)
})

/** 行优先分列：第 i 个素材放入第 i % 列数 的列 */
const columns = computed<InspirationOut[][]>(() => {
  const cols: InspirationOut[][] = Array.from({ length: colCount.value }, () => [])
  props.items.forEach((item, i) => cols[i % colCount.value].push(item))
  return cols
})

// ===== 定位模式：列表加载后滚动到首个被定位素材 =====
watch(
  () => props.items,
  async () => {
    if (!props.focusedIds?.length) return
    await nextTick()
    const first = props.items.find((i) => props.focusedIds?.includes(i.id))
    if (!first) return
    document
      .querySelector(`.masonry-cell[data-insp-id="${first.id}"]`)
      ?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  },
)
</script>

<template>
  <div class="masonry-container">
    <div
      ref="gridRef"
      class="masonry-grid"
      :class="'density-' + (density || DEFAULT_GRID_DENSITY)"
      role="list"
      aria-label="素材列表"
      @keydown="handleGridKeydown"
      @focusin="handleGridFocusIn"
    >
      <div v-for="(col, ci) in columns" :key="ci" class="masonry-column">
        <div
          v-for="item in col"
          :key="item.id"
          class="masonry-cell"
          role="listitem"
          :class="{ focused: focusedIds?.includes(item.id) }"
          :data-insp-id="item.id"
        >
          <InspirationCard
            :item="item"
            :badge="badges?.[item.id]"
            :selectable="selectable"
            :selected="selectable ? selectedIds?.has(item.id) : false"
            :show-actions="showActions !== false"
            :show-favorite="showFavorite"
            :show-delete="showDelete"
            :delete-confirm="deleteConfirm"
            :favorite-pending="pendingFavoriteIds?.has(item.id) ?? false"
            :show-rating="showRating"
            :hover-zoom="hoverZoom"
            :show-view-button="showViewButton"
            :tab-index="keyboardNav ? (activeId === item.id ? 0 : -1) : undefined"
            :show-extract="showExtract"
            @extract="emit('extract', item.id)"
            @delete="emit('delete', item.id)"
            @toggle-favorite="emit('toggleFavorite', item.id)"
            @rate="(v: number) => emit('rate', item.id, v)"
            @approve="emit('approve', item.id)"
            @toggle-select="emit('toggleSelect', item.id)"
          />
        </div>
      </div>
    </div>

    <!-- 加载指示器 -->
    <div v-if="loading" class="loading-bar" role="status" aria-label="素材加载中">
      <a-spin :size="14" />
      <span style="margin-left: 8px">加载中...</span>
    </div>

    <!-- 空状态 -->
    <a-empty
      v-if="!loading && items.length === 0"
      :description="emptyText || '还没有素材，去上传或采集一些吧'"
      style="margin-top: 80px"
    />
  </div>
</template>

<style scoped>
/* 行优先分列容器：每列等宽、顶部对齐 */
.masonry-grid {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}

.masonry-grid.density-compact {
  gap: 8px;
}

.masonry-grid.density-comfortable {
  gap: 24px;
}

.masonry-column {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.masonry-grid.density-compact .masonry-column {
  gap: 8px;
}

.masonry-grid.density-comfortable .masonry-column {
  gap: 24px;
}

.masonry-cell {
  width: 100%;
}

/* 定位模式：被定位素材金色描边 + 角标，加载时闪烁提示 */
.masonry-cell.focused {
  position: relative;
  border-radius: var(--radius-md);
  box-shadow:
    0 0 0 3px #f0a020,
    0 0 12px rgba(240, 160, 32, 0.45);
  animation: focus-pulse 1.2s ease-in-out 2;
}

.masonry-cell.focused::after {
  content: '已定位';
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 5;
  padding: 2px 8px;
  border-radius: var(--radius-md);
  background: var(--amber-fill);
  color: var(--on-accent);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.6;
  pointer-events: none;
}

@keyframes focus-pulse {
  0%,
  100% {
    box-shadow:
      0 0 0 3px #f0a020,
      0 0 12px rgba(240, 160, 32, 0.45);
  }
  50% {
    box-shadow:
      0 0 0 6px #f0a020,
      0 0 20px rgba(240, 160, 32, 0.8);
  }
}

.loading-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  color: var(--ink-3);
}

/* ── 印样台网格：收窄缝隙、去掉圆角与发光；定位用松烟绿角线而不是金色光晕 ── */
.masonry-grid {
  gap: 10px;
}

.masonry-column {
  gap: 10px;
}

.masonry-grid.density-compact {
  gap: 4px;
}

.masonry-grid.density-compact .masonry-column {
  gap: 4px;
}

.masonry-grid.density-comfortable {
  gap: 20px;
}

.masonry-grid.density-comfortable .masonry-column {
  gap: 20px;
}

.masonry-cell.focused {
  border-radius: 0;
  box-shadow: none;
  outline: 2px solid var(--pine);
  outline-offset: 1px;
  animation: none;
}

.masonry-cell.focused::after {
  content: '已定位';
  top: 6px;
  left: 6px;
  padding: 1px 6px;
  border-radius: 2px;
  background: var(--pine-fill);
  color: var(--on-accent);
  font-size: 11px;
  font-weight: 500;
}

.loading-bar {
  color: var(--ink-3);
  font-size: var(--type-13);
}

/* 空态：像一张未放样张的台面，文案留在页内而不是居中大图标 */
.masonry-container :deep(.arco-empty) {
  padding: 56px 24px;
  border: 1px dashed var(--line-strong);
  background: var(--sheet);
}

.masonry-container :deep(.arco-empty-description) {
  color: var(--ink-3);
}
</style>
