<script setup lang="ts">
/** 首页：瀑布流展示素材，支持筛选、排序、密度调节和分页。 */

import { ref, computed, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import MasonryGrid from '@/components/inspiration/MasonryGrid.vue'
import BatchActionBar from '@/components/inspiration/BatchActionBar.vue'
import HomeActiveFilters from '@/components/home/HomeActiveFilters.vue'
import HomeFilterBar from '@/components/home/HomeFilterBar.vue'
import TrashReasonModal from '@/components/inspiration/TrashReasonModal.vue'
import CollectionPickerModal from '@/components/collection/CollectionPickerModal.vue'
import { useInspirationsStore } from '@/stores/inspirations'
import { useTagsStore } from '@/stores/tags'
import { useBatchSelection } from '@/composables/useBatchSelection'
import { useInspirationFilters } from '@/composables/useInspirationFilters'
import { useHomeActions } from '@/composables/useHomeActions'
import {
  buildBrowseParams,
  parseBrowsePage,
  storedBrowsePageSize,
  PAGE_SIZE_STORAGE_KEY,
} from '@/utils/browseQuery'
import { scrollPageToTop } from '@/utils/pageScroll'
import type { GridDensity } from '@/constants/gridDensity'

const router = useRouter()
const route = useRoute()
const store = useInspirationsStore()
const tagsStore = useTagsStore()
const {
  batchMode,
  selectedIds,
  selectedCount,
  enterBatchMode,
  exitBatchMode,
  toggleSelect,
  toggleSelectAll,
  batchFavorite,
  batchTrash,
  batchAddTags,
  batchLinkBloggers,
  batchUpdate,
} = useBatchSelection()

// ── 筛选状态（从 URL query 初始化）──

/** 筛选域（状态 + 选项 + setter）：视图自己只用其中一部分，另外整份传给筛选栏组件 */
const filters = useInspirationFilters({
  // 跨域回调：筛选/排序变化 → 退出定位 + 回第一页 + 重新加载 + 同步 URL
  reloadFirstPage: () => onFilterChange(),
  loadPage: (page: number) => loadPage(page),
})

/** 视图直接用到的那部分（构建请求参数 / 同步 URL / 定位模式 / 批量候选标签） */
const {
  sourceFilter,
  mediaFilter,
  statusFilter,
  qualityFilter,
  colorFilter,
  sortMode,
  ratingMin,
  generationRunId,
  randomSeed,
  selectedTags,
  focusedIds,
  allTagNames,
  filtersActive,
  loadDominantColors,
  clearFocus,
  ensureRandomSeed,
  regenerateRandomSeed,
} = filters

const density = ref<GridDensity>(
  (localStorage.getItem('masonry-density') as GridDensity) || 'standard',
)

const currentPage = ref(parseBrowsePage(route.query.page))
// 每页数量同样持久化，避免刷新后重置（与排序/密度偏好行为一致）
const pageSize = ref(storedBrowsePageSize())
watch(pageSize, (v) => {
  localStorage.setItem(PAGE_SIZE_STORAGE_KEY, String(v))
})

const totalPages = computed(() => Math.ceil(store.total / pageSize.value))

// ── URL 同步 ──

function syncUrl() {
  const query: Record<string, string> = {}
  if (focusedIds.value.length > 0) {
    query.focus = focusedIds.value.join(',')
  }
  if (sourceFilter.value !== 'all') query.source = sourceFilter.value
  if (mediaFilter.value !== 'all') query.media = mediaFilter.value
  if (statusFilter.value !== 'all') query.status = statusFilter.value
  if (qualityFilter.value !== 'all') query.quality = qualityFilter.value
  if (selectedTags.value.length > 0) query.tags = selectedTags.value.join(',')
  if (colorFilter.value) query.color = colorFilter.value
  if (ratingMin.value) query.rating_min = ratingMin.value
  if (generationRunId.value) query.run_id = generationRunId.value
  if (sortMode.value !== 'newest') query.sort = sortMode.value
  if (sortMode.value === 'random' && randomSeed.value) query.seed = randomSeed.value
  if (currentPage.value > 1) query.page = String(currentPage.value)
  router.replace({ query })
}

// ── 数据加载 ──

/** 构建列表请求参数：与 DetailView 的浏览上下文共用同一映射，保证筛选排序一致 */
function buildParams(page: number) {
  // 定位模式：仅按 ID 精确展示被定位的素材，忽略其余筛选（保证素材一定可见）
  if (focusedIds.value.length > 0) {
    return { page, size: pageSize.value, ids: focusedIds.value.join(',') }
  }
  return buildBrowseParams(
    {
      source: sourceFilter.value,
      media: mediaFilter.value,
      status: statusFilter.value,
      quality: qualityFilter.value,
      tags: selectedTags.value.join(','),
      color: colorFilter.value,
      rating_min: ratingMin.value,
      run_id: generationRunId.value,
      sort: sortMode.value,
      seed: randomSeed.value,
    },
    page,
    pageSize.value,
  )
}

async function loadPage(page: number) {
  const targetPage = parseBrowsePage(page)
  const previousPage = currentPage.value
  // 分页/筛选变化时清空选择并退出批量模式，避免对屏幕外旧选择继续批量操作
  if (batchMode.value) exitBatchMode()
  ensureRandomSeed()
  currentPage.value = targetPage
  syncUrl()
  scrollPageToTop()
  const ok = await store.load(buildParams(targetPage))
  if (!ok) {
    currentPage.value = previousPage
    syncUrl()
  }
}

// ── 筛选/排序变更时重新加载第一页 ──

/** 清掉「只看某个出图批次入库的素材」（B5 反查入口的关闭按钮） */
function clearRunFilter() {
  generationRunId.value = ''
  void loadPage(1)
}

function onFilterChange() {
  // 定位模式下修改筛选 = 主动退出定位，回到完整列表按新条件浏览
  if (focusedIds.value.length > 0) {
    focusedIds.value = []
    Message.info('已退出定位模式')
  }
  ensureRandomSeed()
  void loadPage(1)
}

/** 随机排序「换一批」：生成新种子后回到第一页 */
function shuffleRandom() {
  regenerateRandomSeed()
  void loadPage(1)
}

function setDensity(d: GridDensity) {
  density.value = d
  localStorage.setItem('masonry-density', d)
}

const {
  saveCollectionOpen,
  saveCollectionName,
  openSaveCollection,
  confirmSaveCollection,
  collectionPickerOpen,
  handleAddToCollection,
  trashModalOpen,
  pendingTrashIds,
  handleDelete,
  confirmTrash,
  handleBatchTrash,
  handleToggleFavorite,
  handleRate,
  checkingQuality,
  handleBatchQualityCheck,
  handleApprove,
  handleBatchFavorite,
  handleBatchAddTags,
  handleBatchAddBloggers,
  handleBatchUpdate,
} = useHomeActions({
  store,
  tagsStore,
  batch: {
    batchFavorite,
    batchTrash,
    batchAddTags,
    batchLinkBloggers,
    batchUpdate,
    exitBatchMode,
    selectedIds,
  },
  filters: {
    filtersActive,
    sourceFilter,
    mediaFilter,
    statusFilter,
    qualityFilter,
    selectedTags,
    colorFilter,
    ratingMin,
  },
  currentPage,
  loadPage,
})

const currentPageIds = computed(() => store.items.map((i) => i.id))
/** 当前页是否已全选 */
const allSelected = computed(
  () => store.items.length > 0 && store.items.every((i) => selectedIds.value.has(i.id)),
)

// ── 快捷键帮助 / 页面级键盘入口（网格内方向键由 MasonryGrid 处理）──
const showShortcuts = ref(false)

const SHORTCUTS = [
  { keys: '← / →', desc: '上一张 / 下一张素材' },
  { keys: '↑ / ↓', desc: '按当前列数上移 / 下移一排' },
  { keys: 'Home / End', desc: '当前页第一张 / 最后一张' },
  { keys: 'Enter', desc: '打开当前素材（遵循全局打开方式）' },
  { keys: 'F', desc: '收藏 / 取消收藏当前素材' },
  { keys: 'Space', desc: '批量选择模式下勾选 / 取消勾选' },
  { keys: 'Esc', desc: '退出批量选择模式' },
  { keys: '?', desc: '显示本快捷键帮助' },
]

/** Esc 退出批量 / ? 打开帮助；输入控件与其它弹窗打开时不拦截 */
function handleHomeKeydown(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing) return
  if (event.ctrlKey || event.metaKey || event.altKey) return
  const target = event.target as HTMLElement | null
  const tag = target?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) {
    return
  }
  const hasOpenModal = Boolean(
    document.querySelector(
      '.arco-modal-mask:not([style*="display: none"]), .arco-drawer-mask:not([style*="display: none"])',
    ),
  )
  if (hasOpenModal) return
  if (event.key === '?' || (event.key === '/' && event.shiftKey)) {
    event.preventDefault()
    showShortcuts.value = true
    return
  }
  if (event.key === 'Escape' && batchMode.value) {
    event.preventDefault()
    exitBatchMode()
  }
}

/** 批量收藏/取消收藏：成功后同步本地卡片状态 */

// 初始加载（从 URL 恢复页码）+ 预载标签下拉选项与主色调色板
tagsStore.load()
loadDominantColors()
void loadPage(currentPage.value)
</script>

<template>
  <div class="home-page" @keydown="handleHomeKeydown">
    <!-- 顶部标题栏 -->
    <div class="page-header">
      <div class="header-left">
        <h2 class="page-title">素材库</h2>
        <span class="total-count">共 {{ store.total }} 条</span>
        <!-- 出图反查：从生成历史「已入库 N 张」点进来时只显示该批素材 -->
        <a-tag v-if="generationRunId" closable @close="clearRunFilter">
          只看出图批次 #{{ generationRunId }} 入库的素材
        </a-tag>
      </div>
      <div class="header-right">
        <a-button v-if="sortMode === 'random'" size="small" @click="shuffleRandom">换一批</a-button>
        <a-button size="small" @click="router.push('/random-rating')">随机评分</a-button>
        <a-button size="small" @click="openSaveCollection">保存为合集</a-button>
        <a-button size="small" :loading="checkingQuality" @click="handleBatchQualityCheck"
          >批量审核</a-button
        >
        <a-button size="small" @click="enterBatchMode()">批量选择</a-button>
      </div>
    </div>

    <!-- 筛选栏（四组按钮筛选 + 标签/评分/颜色 + 排序/密度/打开方式） -->
    <HomeFilterBar
      :filters="filters"
      :density="density"
      @update:density="setDensity"
      @change="onFilterChange"
    />

    <!-- 当前筛选提示 -->
    <HomeActiveFilters :filters="filters" />

    <!-- 列表加载失败提示 + 重试 -->
    <div v-if="store.error" class="load-error" role="alert">
      <span>{{ store.error }}</span>
      <a-button size="mini" @click="loadPage(currentPage)">重试</a-button>
    </div>

    <!-- 定位模式横幅：展示被定位的素材并高亮，可一键退出回到完整列表 -->
    <div v-if="focusedIds.length > 0" class="focus-banner">
      <span>
        已定位 {{ focusedIds.length }} 张素材（来自「素材管理 → 手机图剪裁」跳过明细），
        列表中已高亮，其余素材暂时隐藏
        <template v-if="store.total < focusedIds.length">
          ；素材库中仅找到 {{ store.total }} 张，其余可能已在垃圾桶或文件缺失
        </template>
        ；修改筛选或点击按钮退出定位。
      </span>
      <a-button size="mini" type="primary" @click="clearFocus">清除定位，返回完整列表</a-button>
    </div>

    <!-- 批量选择操作栏 -->
    <BatchActionBar
      v-if="batchMode"
      :count="selectedCount"
      :all-selected="allSelected"
      :tag-options="allTagNames"
      @favorite="handleBatchFavorite"
      @trash="handleBatchTrash"
      @select-all="toggleSelectAll(currentPageIds)"
      @add-tags="handleBatchAddTags"
      @add-bloggers="handleBatchAddBloggers"
      @update="handleBatchUpdate"
      @add-collection="collectionPickerOpen = true"
      @exit="exitBatchMode()"
    />

    <!-- 加入合集选择器（批量操作） -->
    <CollectionPickerModal
      v-model:visible="collectionPickerOpen"
      :inspiration-ids="[...selectedIds]"
      @added="handleAddToCollection"
    />

    <!-- 移入垃圾桶原因选择（单个/批量共用，必选） -->
    <TrashReasonModal
      v-model:visible="trashModalOpen"
      :count="pendingTrashIds.length"
      @confirm="confirmTrash"
    />

    <!-- 保存为智能合集（命名弹窗） -->
    <a-modal v-model:visible="saveCollectionOpen" title="保存为智能合集" :width="460">
      <p v-if="filtersActive" style="color: var(--ink-3); font-size: 12px; margin-top: 0">
        将把当前筛选条件保存为智能合集，合集内容随素材库动态更新。
      </p>
      <p v-else style="color: var(--amber); font-size: 12px; margin-top: 0">
        当前没有筛选条件——智能合集会匹配全部素材。建议先设置筛选条件。
      </p>
      <a-input
        v-model="saveCollectionName"
        placeholder="合集名称（1~50 字）"
        allow-clear
        max-length="50"
        @keyup.enter="confirmSaveCollection"
      />
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px">
          <a-button size="small" @click="saveCollectionOpen = false">取消</a-button>
          <a-button size="small" type="primary" @click="confirmSaveCollection">保存</a-button>
        </div>
      </template>
    </a-modal>

    <!-- 瀑布流 -->
    <MasonryGrid
      :items="store.items"
      :loading="store.loading"
      :density="density"
      :hover-zoom="qualityFilter === 'ai'"
      :selectable="batchMode"
      :selected-ids="selectedIds"
      :show-view-button="batchMode"
      :show-actions="!batchMode"
      :show-rating="!batchMode"
      :pending-favorite-ids="store.pendingFavoriteIds"
      :focused-ids="focusedIds"
      :delete-confirm="false"
      keyboard-nav
      @delete="handleDelete"
      @toggle-favorite="handleToggleFavorite"
      @rate="handleRate"
      @approve="handleApprove"
      @toggle-select="toggleSelect"
    />

    <!-- 快捷键帮助 -->
    <a-modal v-model:visible="showShortcuts" title="快捷键" :width="460" :footer="false">
      <p class="shortcut-hint">
        方向键 / Enter / F / Space 在卡片获得焦点后生效；? 与 Esc
        在页面内生效。输入框、下拉框或其它弹窗打开时不拦截按键。
      </p>
      <ul class="shortcut-list">
        <li v-for="item in SHORTCUTS" :key="item.keys">
          <kbd>{{ item.keys }}</kbd>
          <span>{{ item.desc }}</span>
        </li>
      </ul>
    </a-modal>

    <!-- 分页 -->
    <div v-if="totalPages > 1" class="pagination-wrapper">
      <a-pagination
        v-model:current="currentPage"
        :total="store.total"
        :page-size="pageSize"
        show-page-size
        :page-size-options="[25, 50, 100]"
        @change="loadPage"
        @page-size-change="
          (s: number) => {
            pageSize = s
            loadPage(1)
          }
        "
      />
    </div>
  </div>
</template>

<style scoped>
.home-page {
  max-width: 1800px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.header-left {
  display: flex;
  align-items: baseline;
  gap: 12px;
}

.header-left h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
}

.total-count {
  font-size: 14px;
  color: var(--ink-3);
}

.load-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  margin-bottom: 10px;
  border: 1px solid var(--danger-border, #f53f3f);
  border-radius: var(--radius-md);
  color: var(--danger-text, #cb2634);
  background: var(--danger-soft, #ffece8);
  font-size: 13px;
}

.header-right {
  display: flex;
  gap: 8px;
}

/* 定位模式横幅（裁剪跳过素材跳转） */
.focus-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 8px 12px;
  margin-bottom: 10px;
  background: var(--sheet-2);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--amber);
}

.pagination-wrapper {
  display: flex;
  justify-content: center;
  padding: 24px 0;
}

/* ── 印样台页眉：左对齐标题 + 老式数字计数，右操作保持次级按钮 ── */
.home-page {
  max-width: 1680px;
  margin: 0 auto;
}

.page-header {
  align-items: flex-end;
  padding-bottom: 16px;
  margin-bottom: 18px;
  border-bottom: 1px solid var(--line);
}

.header-left {
  align-items: baseline;
  gap: 14px;
}

.header-left h2 {
  margin: 0;
  font-size: 32px;
  font-weight: 600;
  line-height: 1.1;
  color: var(--ink);
}

.total-count {
  font-family: var(--font-numeric);
  font-variant-numeric: tabular-nums lining-nums;
  font-size: 16px;
  color: var(--ink-2);
  padding-left: 14px;
  border-left: 1px solid var(--line-strong);
}

.header-right {
  display: flex;
  gap: 8px;
}

/* 定位模式横幅：档案便签样式，不用黄色圆角块 */
.focus-banner {
  padding: 8px 12px;
  margin-bottom: 12px;
  background: var(--sheet);
  border: 1px solid var(--line);
  border-left: 2px solid var(--pine);
  border-radius: 0;
  font-size: 13px;
  color: var(--ink-2);
}

.pagination-wrapper {
  border-top: 1px solid var(--line);
  padding: 20px 0 8px;
}

@media (max-width: 767px) {
  .page-header {
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }

  .header-right {
    flex-wrap: wrap;
  }

  .header-left h2 {
    font-size: 26px;
  }
}

/* 375 / 窄屏：分页（页码 + 每页条数选择）允许换行，不产生横向溢出 */
@media (max-width: 767px) {
  .pagination-wrapper :deep(.arco-pagination) {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    row-gap: 8px;
    max-width: 100%;
  }

  .pagination-wrapper :deep(.arco-pagination-list) {
    flex-wrap: wrap;
  }
}

/* 768~900（iPad 竖屏）：标题与操作按钮允许换行，避免页眉横向溢出 */
@media (max-width: 900px) {
  .page-header {
    flex-wrap: wrap;
    gap: 10px;
  }

  .header-right {
    flex-wrap: wrap;
  }

  .header-left {
    flex-wrap: wrap;
    row-gap: 6px;
  }
}

/* 375：分页强制换行，避免页码列表把内容撑出视口 */
@media (max-width: 767px) {
  .pagination-wrapper :deep(.arco-pagination) {
    display: flex !important;
    flex-wrap: wrap !important;
    justify-content: center;
    width: 100%;
    row-gap: 8px;
  }

  .pagination-wrapper :deep(.arco-pagination-list) {
    flex-wrap: wrap !important;
    justify-content: center !important;
    max-width: 100%;
  }

  .pagination-wrapper :deep(.arco-pagination-options) {
    display: none;
  }
}

/* 分页列表宽度跟随视口，保证换行真的生效（Arco list 默认 max-content） */
@media (max-width: 767px) {
  .pagination-wrapper :deep(.arco-pagination) {
    width: 100% !important;
  }

  .pagination-wrapper :deep(.arco-pagination-list) {
    width: 100% !important;
    min-width: 0 !important;
  }
}

/* 375：分页只保留 上一页 / 当前页 / 下一页 —— 页码列表是 inline 流，换行不可靠 */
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

/* 375：页眉操作改成一行横滑，避免四个按钮占去两行高度 */
@media (max-width: 600px) {
  .header-right {
    flex-wrap: nowrap;
    overflow-x: auto;
    max-width: 100%;
    padding-bottom: 2px;
  }

  .header-right :deep(.arco-btn) {
    flex: 0 0 auto;
  }
}

/* 快捷键帮助 */
.shortcut-hint {
  margin: 0 0 12px;
  color: var(--ink-3);
  font-size: 12px;
}

.shortcut-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.shortcut-list li {
  display: flex;
  align-items: baseline;
  gap: 12px;
  font-size: 13px;
  color: var(--ink-2);
}

.shortcut-list kbd {
  min-width: 72px;
  padding: 1px 6px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
  color: var(--ink);
  font-family: var(--font-numeric);
  font-size: 12px;
  text-align: center;
}
</style>
