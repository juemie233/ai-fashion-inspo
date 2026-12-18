<script setup lang="ts">
/** 素材库筛选栏：来源 / 媒体 / 状态 / 质量四组按钮筛选、标签与评分下拉、主色调色板，
 *  以及排序、瀑布流密度、素材打开方式三个控件。
 *
 * 从 HomeView.vue 抽出（视图只做编排）。筛选状态仍由视图侧的 useInspirationFilters()
 * 持有——通过 filters 参数整份传入（一组 ref + 选项 + setter），本组件不再重复定义
 * 筛选状态；筛选值变化后的「退出定位 + 回第一页 + 重新加载 + 同步 URL」由视图处理。
 */

import { computed } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useUiStore, type MaterialOpenMode } from '@/stores/ui'
// 只用它的返回类型，不在这里实例化（实例在视图里，状态必须唯一）
import { useInspirationFilters } from '@/composables/useInspirationFilters'
import { GRID_DENSITY_OPTIONS, type GridDensity } from '@/constants/gridDensity'

/** 筛选域返回值：状态 + 选项 + setter */
type Filters = ReturnType<typeof useInspirationFilters>

const props = defineProps<{
  /** 视图侧 useInspirationFilters() 的返回值 */
  filters: Filters
  /** 当前瀑布流密度 */
  density: GridDensity
}>()

const emit = defineEmits<{
  /** 点密度按钮：视图负责写入 localStorage（偏好持久化） */
  (e: 'update:density', v: GridDensity): void
  /** 标签 / 评分 / 排序下拉变更：视图负责退出定位、回第一页并重载 */
  (e: 'change'): void
}>()

// 解构出模板要用的名字（都是 ref / 函数，模板自动解包）
const {
  sourceFilter,
  mediaFilter,
  statusFilter,
  qualityFilter,
  sourceOptions,
  mediaOptions,
  statusOptions,
  qualityOptions,
  selectedTags,
  colorFilter,
  dominantColors,
  tagFilterOptions,
  ratingMin,
  ratingOptions,
  sortOptions,
  sortMode,
  setSourceFilter,
  setMediaFilter,
  setStatusFilter,
  setQualityFilter,
  setColorFilter,
} = props.filters

const densityOptions = GRID_DENSITY_OPTIONS

// ── 素材打开模式（全局偏好，直接读 ui store）──
const uiStore = useUiStore()
const materialOpenMode = computed({
  get: () => uiStore.materialOpenMode,
  set: (v: MaterialOpenMode) => uiStore.setMaterialOpenMode(v),
})

/** 切换提示：明确该设置的作用范围，避免误以为只影响本页 */
function onOpenModeChange() {
  Message.info(materialOpenMode.value === 'new_tab' ? '素材将在新标签页打开' : '素材将在当前页打开')
}
</script>

<template>
  <!-- 筛选栏 -->
  <div class="filter-bar">
    <!-- 来源筛选 -->
    <div class="filter-group">
      <a-button
        v-for="opt in sourceOptions"
        :key="opt.value"
        size="mini"
        :type="sourceFilter === opt.value ? 'primary' : 'secondary'"
        @click="setSourceFilter(opt.value)"
      >
        {{ opt.label }}
      </a-button>
    </div>

    <a-divider direction="vertical" style="height: 20px" />

    <!-- 媒体筛选 -->
    <div class="filter-group">
      <a-button
        v-for="opt in mediaOptions"
        :key="opt.value"
        size="mini"
        :type="mediaFilter === opt.value ? 'primary' : 'secondary'"
        @click="setMediaFilter(opt.value)"
      >
        {{ opt.label }}
      </a-button>
    </div>

    <a-divider direction="vertical" style="height: 20px" />

    <!-- 状态筛选 -->
    <div class="filter-group">
      <a-button
        v-for="opt in statusOptions"
        :key="opt.value"
        size="mini"
        :type="statusFilter === opt.value ? 'primary' : 'secondary'"
        @click="setStatusFilter(opt.value)"
      >
        {{ opt.label }}
      </a-button>
    </div>

    <a-divider direction="vertical" style="height: 20px" />

    <!-- 质量审核筛选 -->
    <div class="filter-group">
      <a-button
        v-for="opt in qualityOptions"
        :key="opt.value"
        size="mini"
        :type="qualityFilter === opt.value ? 'primary' : 'secondary'"
        @click="setQualityFilter(opt.value)"
      >
        {{ opt.label }}
      </a-button>
    </div>

    <a-divider direction="vertical" style="height: 20px" />

    <!-- 标签筛选（多选，需同时包含） -->
    <div class="filter-group">
      <a-select
        v-model="selectedTags"
        multiple
        filterable
        allow-clear
        :options="tagFilterOptions"
        placeholder="按标签筛选"
        size="mini"
        style="width: 220px"
        @change="emit('change')"
      />
    </div>

    <a-divider direction="vertical" style="height: 20px" />

    <!-- 颜色筛选（主色调色板，数据驱动） -->
    <div v-if="dominantColors.length > 0" class="filter-group color-filter" title="按主色调筛选">
      <span
        v-for="c in dominantColors"
        :key="c.color"
        class="color-swatch"
        :class="{ active: colorFilter === c.color }"
        :style="{ background: c.color }"
        :title="`${c.color}（${c.count} 个素材）`"
        @click="setColorFilter(colorFilter === c.color ? '' : c.color)"
      />
      <a-button v-if="colorFilter" size="mini" type="text" @click="setColorFilter('')">
        清除颜色
      </a-button>
    </div>

    <a-divider v-if="dominantColors.length > 0" direction="vertical" style="height: 20px" />

    <!-- 评分筛选（评分 >= 指定值） -->
    <div class="filter-group">
      <a-select
        v-model="ratingMin"
        :options="ratingOptions"
        placeholder="评分筛选"
        size="mini"
        style="width: 130px"
        @change="emit('change')"
      />
    </div>

    <div style="flex: 1" />

    <!-- 排序 + 密度 -->
    <div class="control-group">
      <a-select
        v-model="sortMode"
        :options="sortOptions"
        size="mini"
        style="width: 110px"
        @change="emit('change')"
      />

      <a-button-group size="mini">
        <a-button
          v-for="d in densityOptions"
          :key="d.value"
          :type="density === d.value ? 'primary' : 'secondary'"
          @click="emit('update:density', d.value)"
        >
          {{ d.label }}
        </a-button>
      </a-button-group>

      <!-- 素材打开模式：全局生效（素材库/搜索/合集/相似推荐等所有素材卡片） -->
      <a-tooltip
        content="点击素材卡片时的打开方式，全局生效（素材库、搜索、收藏合集、相似推荐等所有素材入口）；偏好自动保存"
      >
        <a-radio-group
          v-model="materialOpenMode"
          type="button"
          size="mini"
          @change="onOpenModeChange"
        >
          <a-radio value="new_tab">新页打开</a-radio>
          <a-radio value="current_tab">当前页打开</a-radio>
        </a-radio-group>
      </a-tooltip>
    </div>
  </div>
</template>

<style scoped>
/* 筛选栏 */
.filter-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  margin-bottom: 8px;
  background: var(--sheet-2);
  border-radius: var(--radius-md);
  flex-wrap: wrap;
}

.filter-group {
  display: flex;
  gap: 4px;
}

/* 颜色筛选色板 */
.color-filter {
  align-items: center;
}
.color-swatch {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  cursor: pointer;
  border: 2px solid transparent;
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.08);
  transition:
    transform 0.1s,
    border-color 0.1s;
}
.color-swatch:hover {
  transform: scale(1.15);
}
.color-swatch.active {
  border-color: var(--pine);
}
.color-chip {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  margin-right: 4px;
  vertical-align: middle;
}

.control-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

/* ── 印样台「索引条」：筛选是一排索引项，选中的像页签一样露出朱砂底线 ── */
.filter-bar {
  gap: 8px;
  padding: 10px 14px;
  margin-bottom: 14px;
  background: var(--sheet);
  border: 1px solid var(--line);
  border-radius: 0;
}

.filter-bar :deep(.arco-divider-vertical) {
  height: 16px;
  margin: 0 2px;
  border-color: var(--line);
}

.filter-group {
  gap: 3px;
}

/* 筛选 chip：默认是安静的文字索引，不用实心胶囊 */
.filter-bar :deep(.arco-btn-size-mini) {
  height: 26px;
  padding: 0 9px;
  font-size: 12px;
  font-weight: 400;
  border-radius: 2px;
  background: transparent;
  border: 1px solid transparent;
  color: var(--ink-2);
}

.filter-bar :deep(.arco-btn-size-mini:hover) {
  background: transparent;
  border-color: var(--line);
  color: var(--ink);
}

/* 选中项：墨字 + 朱砂细底线（真实状态，不用整块高亮） */
.filter-bar :deep(.arco-btn-primary.arco-btn-size-mini) {
  background: transparent;
  border: 1px solid transparent;
  color: var(--ink);
  font-weight: 600;
  box-shadow: inset 0 -2px 0 var(--seal);
}

.filter-bar :deep(.arco-btn-text.arco-btn-size-mini) {
  color: var(--ink-3);
}

/* 下拉控件：小号、方角、纸面 */
.filter-bar :deep(.arco-select) {
  border-radius: 2px;
}

.filter-bar :deep(.arco-select-view) {
  border-radius: 2px;
  border-color: var(--line);
  background: var(--paper);
  font-size: 12px;
}

.filter-bar :deep(.arco-select-view-value) {
  font-size: 12px;
}

/* 密度 / 打开方式这种成组控件：细线方框，选中墨底 */
.filter-bar :deep(.arco-btn-group .arco-btn) {
  border-radius: 0;
  height: 26px;
  font-size: 12px;
}

.filter-bar :deep(.arco-radio-group-button) {
  border-radius: 2px;
  overflow: hidden;
  border: 1px solid var(--line);
}

.filter-bar :deep(.arco-radio-button) {
  font-size: 12px;
  color: var(--ink-2);
  background: transparent;
}

.filter-bar :deep(.arco-radio-button.arco-radio-checked) {
  background: var(--pine-fill);
  color: var(--on-accent);
}

/* 主色调色板：方形色票，选中用墨色描边 */
.color-swatch {
  width: 14px;
  height: 14px;
  border-radius: 1px;
  border: 2px solid transparent;
  box-shadow: 0 0 0 1px rgba(28, 32, 30, 0.1);
}

.color-swatch:hover {
  transform: none;
  box-shadow: 0 0 0 1px var(--ink-3);
}

.color-swatch.active {
  border-color: var(--sheet);
  box-shadow: 0 0 0 2px var(--ink);
}

@media (max-width: 767px) {
  .filter-bar {
    padding: 8px 10px;
    gap: 6px;
    flex-wrap: nowrap;
    overflow-x: auto;
    overscroll-behavior-x: contain;
  }

  .filter-bar :deep(.arco-divider-vertical) {
    display: none;
  }

  .filter-group {
    flex-wrap: nowrap;
  }
}

/* 窄屏：筛选条整体横向滚动（一行），控件组自身不换行、不撑高 */
@media (max-width: 767px) {
  .filter-bar {
    align-items: center;
    flex-wrap: nowrap;
    overflow-x: auto;
    padding: 8px 10px;
    min-height: 56px;
  }

  .filter-bar > div[style*='flex: 1'] {
    display: none;
  }

  .control-group {
    flex-wrap: nowrap;
    flex: 0 0 auto;
  }

  .control-group :deep(.arco-radio-group) {
    display: flex;
    flex-wrap: nowrap;
  }

  .color-filter {
    flex-wrap: nowrap;
    flex: 0 0 auto;
    overflow-x: auto;
    max-width: 100%;
  }
}

/* 触屏：色票与单选组也保持 ≥36 的可点高度/尺寸（与 task-12 的触控下限一致） */
@media (pointer: coarse) {
  .filter-bar :deep(.arco-radio-button) {
    min-height: 36px;
    display: inline-flex;
    align-items: center;
  }

  .filter-bar :deep(.arco-btn-group .arco-btn) {
    min-height: 36px;
  }

  .color-swatch {
    width: 22px;
    height: 22px;
  }

  .filter-bar :deep(.arco-select-view) {
    min-height: 36px;
  }
}

/* 色板组自身允许换行（25 个色票在 768 宽会超出筛选条） */
.color-filter {
  flex-wrap: wrap;
}

@media (pointer: coarse) {
  .color-swatch {
    width: 20px;
    height: 20px;
  }
}

/* 375：主色调色板对手机过密，交给搜索页的颜色筛选；筛选条保持单行可横滑 */
@media (max-width: 767px) {
  .color-filter {
    display: none;
  }
}
</style>
