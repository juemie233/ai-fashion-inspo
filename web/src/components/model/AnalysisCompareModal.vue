<script setup lang="ts">
/** 分析结果对比弹窗：任选两条分析结果，对比提示词、标签、耗时与解析响应。 */

import { computed, ref, watch } from 'vue'
import { getFileUrl } from '@/api/inspirations'
import { CATEGORY_LABELS } from '@/constants/tag'
import { formatDate, formatMs } from '@/utils/format'
import type { CompareData } from '@/types/analysis'

type CompareAnalysis = CompareData['analyses'][number]

const props = defineProps<{
  visible: boolean
  loading: boolean
  data: CompareData | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
}>()

const analyses = computed<CompareAnalysis[]>(() => props.data?.analyses ?? [])
const canCompare = computed(() => analyses.value.length >= 2)
const leftId = ref<number | null>(null)
const rightId = ref<number | null>(null)

/** 默认选首末两次成功分析（保留原「首次 → 末次」语义）；成功不足两次时取前两条 */
function resetSelection(): void {
  const list = analyses.value
  if (!list.length) {
    leftId.value = null
    rightId.value = null
    return
  }
  if (list.length === 1) {
    leftId.value = list[0]!.id
    rightId.value = null
    return
  }
  const successes = list.filter((item) => item.status === 'success')
  if (successes.length >= 2) {
    leftId.value = successes[0]!.id
    rightId.value = successes[successes.length - 1]!.id
    return
  }
  leftId.value = list[0]!.id
  rightId.value = list[1]!.id
}

watch(() => props.data, resetSelection, { immediate: true })

function promptPickerLabel(item: CompareAnalysis): string {
  const name = item.prompt_name?.trim()
  if (name && item.prompt_version) return `${name}（${item.prompt_version}）`
  if (name) return name
  if (item.prompt_version) return `Prompt ${item.prompt_version}`
  return '无 Prompt 记录'
}

const pickerOptions = computed(() =>
  analyses.value.map((item, idx) => ({
    label: `#${idx + 1} ${item.model_name} · ${promptPickerLabel(item)} · ${item.status === 'success' ? '成功' : '失败'}`,
    value: item.id,
  })),
)

/** 默认选择策略提示（成功记录不足两条时默认取前两条，避免文案与实际不符） */
const defaultSelectionHint = computed(() =>
  analyses.value.filter((item) => item.status === 'success').length >= 2
    ? '默认选中首末两次成功分析'
    : '成功记录不足两次，默认选中前两条',
)

// 左右各排除对方当前值，保证始终是两条不同记录；需要互换时点「交换左右」
const leftOptions = computed(() =>
  pickerOptions.value.filter((option) => option.value !== rightId.value),
)
const rightOptions = computed(() =>
  pickerOptions.value.filter((option) => option.value !== leftId.value),
)

const selectedLeft = computed<CompareAnalysis | null>(
  () => analyses.value.find((item) => item.id === leftId.value) ?? null,
)
const selectedRight = computed<CompareAnalysis | null>(
  () => analyses.value.find((item) => item.id === rightId.value) ?? null,
)

function toAnalysisId(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function onLeftChange(value: unknown): void {
  const id = toAnalysisId(value)
  if (id !== null) leftId.value = id
}

function onRightChange(value: unknown): void {
  const id = toAnalysisId(value)
  if (id !== null) rightId.value = id
}

function swapSelection(): void {
  const left = leftId.value
  leftId.value = rightId.value
  rightId.value = left
}

function tagNames(analysis: CompareAnalysis | null): string[] {
  const raw = analysis?.structured_tags ?? []
  return [...new Set(raw)]
}

const leftTags = computed(() => tagNames(selectedLeft.value))
const rightTags = computed(() => tagNames(selectedRight.value))

const tagDiff = computed(() => {
  if (!selectedLeft.value || !selectedRight.value) return null
  const leftSet = new Set(leftTags.value)
  const rightSet = new Set(rightTags.value)
  return {
    common: [...leftSet].filter((name) => rightSet.has(name)).sort(),
    onlyLeft: [...leftSet].filter((name) => !rightSet.has(name)).sort(),
    onlyRight: [...rightSet].filter((name) => !leftSet.has(name)).sort(),
  }
})

function tagColor(side: 'left' | 'right', name: string): string {
  const diff = tagDiff.value
  if (!diff) return 'arcoblue'
  if (diff.common.includes(name)) return 'arcoblue'
  if (side === 'left' && diff.onlyLeft.includes(name)) return 'green'
  if (side === 'right' && diff.onlyRight.includes(name)) return 'orangered'
  return 'arcoblue'
}

function tagCount(analysis: CompareAnalysis | null): number {
  if (!analysis) return 0
  if (analysis.structured_tags?.length) return new Set(analysis.structured_tags).size
  return Object.values(analysis.tags_count ?? {}).reduce(
    (sum, count) => sum + (typeof count === 'number' ? count : 0),
    0,
  )
}

const tagCountDelta = computed(() => {
  if (!selectedLeft.value || !selectedRight.value) return null
  return tagCount(selectedRight.value) - tagCount(selectedLeft.value)
})

const timeDeltaMs = computed(() => {
  const left = selectedLeft.value?.processing_time_ms
  const right = selectedRight.value?.processing_time_ms
  if (typeof left !== 'number' || typeof right !== 'number') return null
  return right - left
})

const promptRelation = computed(() => {
  const left = selectedLeft.value
  const right = selectedRight.value
  if (!left || !right) return '—'
  const leftVersion = left.prompt_version ?? ''
  const rightVersion = right.prompt_version ?? ''
  if (leftVersion && rightVersion) {
    return leftVersion === rightVersion ? '提示词相同' : '提示词不同'
  }
  if (left.prompt_text && right.prompt_text) {
    return left.prompt_text === right.prompt_text ? '提示词相同' : '提示词不同'
  }
  return '提示词信息不完整'
})

const promptRelationColor = computed(() => {
  if (promptRelation.value === '提示词相同') return 'green'
  if (promptRelation.value === '提示词不同') return 'orangered'
  return 'gray'
})

const categoryKeys = computed(() => {
  const keys = new Set<string>()
  for (const analysis of [selectedLeft.value, selectedRight.value]) {
    if (!analysis) continue
    for (const key of Object.keys(analysis.tags_count ?? {})) keys.add(key)
  }
  // 后端 tags_count 固定带全部类别键（无该类时为 0）：只展示任一侧非零的类别
  return [...keys].filter(
    (category) =>
      categoryCount(selectedLeft.value, category) > 0 ||
      categoryCount(selectedRight.value, category) > 0,
  )
})

function categoryCount(analysis: CompareAnalysis | null, category: string): number {
  const value = analysis?.tags_count?.[category]
  return typeof value === 'number' ? value : 0
}

function categoryDelta(category: string): number {
  return categoryCount(selectedRight.value, category) - categoryCount(selectedLeft.value, category)
}

function categoryLabel(category: string): string {
  const extra: Record<string, string> = {
    items: '单品明细',
    wear_style: '穿搭风格',
    attributes: '属性',
    colors: '主色',
  }
  return extra[category] || CATEGORY_LABELS[category] || category
}

function formatSignedNumber(value: number): string {
  if (value === 0) return '持平'
  return value > 0 ? `+${value}` : `${value}`
}

function formatTimeDelta(value: number | null): string {
  if (value === null) return '—'
  if (value === 0) return '持平'
  return `${value > 0 ? '右侧多' : '左侧多'} ${formatMs(Math.abs(value))}`
}

function formatTagCountDelta(value: number | null): string {
  if (value === null) return '—'
  if (value === 0) return '持平'
  return `${value > 0 ? '右侧多' : '左侧多'} ${Math.abs(value)} 个`
}

function prettyJson(value: unknown): string {
  if (value == null) return ''
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}
</script>

<template>
  <a-modal
    :visible="props.visible"
    @update:visible="(v: boolean) => emit('update:visible', v)"
    title="分析结果对比"
    :width="'min(1240px, calc(100vw - 24px))'"
    :footer="false"
    :modal-style="{ maxWidth: '1240px' }"
    :mask-closable="true"
  >
    <a-spin :loading="props.loading">
      <template v-if="props.data">
        <div v-if="props.data.thumbnail_path" class="compare-thumbnail">
          <img :src="getFileUrl(props.data.thumbnail_path)" alt="素材缩略图" />
        </div>

        <a-card title="选择两条分析结果" size="small" style="margin-bottom: 12px">
          <div class="compare-picker">
            <div class="picker-side picker-left">
              <span class="picker-label">左侧结果</span>
              <a-select
                :model-value="leftId ?? undefined"
                :options="leftOptions"
                :disabled="!canCompare"
                size="small"
                aria-label="左侧分析结果"
                placeholder="选择一条分析结果"
                @change="onLeftChange"
              />
            </div>
            <a-button size="small" :disabled="!canCompare" @click="swapSelection">
              交换左右
            </a-button>
            <div class="picker-side picker-right">
              <span class="picker-label">右侧结果</span>
              <a-select
                :model-value="rightId ?? undefined"
                :options="rightOptions"
                :disabled="!canCompare"
                size="small"
                aria-label="右侧分析结果"
                placeholder="选择一条分析结果"
                @change="onRightChange"
              />
            </div>
          </div>
          <div class="picker-hint">
            <template v-if="canCompare">
              共 {{ analyses.length }} 条分析记录，{{ defaultSelectionHint }}；可切换为任意两条对比
            </template>
            <template v-else>
              当前只有 {{ analyses.length }} 条分析记录，至少需要两条才能对比
            </template>
          </div>
        </a-card>

        <template v-if="selectedLeft && selectedRight">
          <a-card title="对比摘要" size="small" style="margin-bottom: 12px">
            <div class="compare-grid">
              <div class="compare-pane">
                <div class="pane-title">左侧结果</div>
                <div class="meta-line">模型：{{ selectedLeft.model_name }}</div>
                <div class="meta-line">
                  状态：
                  <a-tag :color="selectedLeft.status === 'success' ? 'green' : 'red'" size="small">
                    {{ selectedLeft.status === 'success' ? '成功' : '失败' }}
                  </a-tag>
                </div>
                <div class="meta-line">
                  时间：<span class="nowrap">{{ formatDate(selectedLeft.created_at) }}</span>
                </div>
                <div class="meta-line">耗时：{{ formatMs(selectedLeft.processing_time_ms) }}</div>
                <div class="meta-line">标签数量：{{ tagCount(selectedLeft) }}</div>
                <div class="meta-line">
                  提示词：{{ selectedLeft.prompt_name || '未记录' }}
                  <span v-if="selectedLeft.prompt_version" class="prompt-version"
                    >（Prompt {{ selectedLeft.prompt_version }}）</span
                  >
                </div>
              </div>
              <div class="compare-pane">
                <div class="pane-title">右侧结果</div>
                <div class="meta-line">模型：{{ selectedRight.model_name }}</div>
                <div class="meta-line">
                  状态：
                  <a-tag :color="selectedRight.status === 'success' ? 'green' : 'red'" size="small">
                    {{ selectedRight.status === 'success' ? '成功' : '失败' }}
                  </a-tag>
                </div>
                <div class="meta-line">
                  时间：<span class="nowrap">{{ formatDate(selectedRight.created_at) }}</span>
                </div>
                <div class="meta-line">耗时：{{ formatMs(selectedRight.processing_time_ms) }}</div>
                <div class="meta-line">标签数量：{{ tagCount(selectedRight) }}</div>
                <div class="meta-line">
                  提示词：{{ selectedRight.prompt_name || '未记录' }}
                  <span v-if="selectedRight.prompt_version" class="prompt-version"
                    >（Prompt {{ selectedRight.prompt_version }}）</span
                  >
                </div>
              </div>
            </div>
            <div class="summary-chips">
              <a-tag size="small" color="arcoblue"
                >耗时差异：{{ formatTimeDelta(timeDeltaMs) }}</a-tag
              >
              <a-tag size="small" color="arcoblue"
                >标签数量差异：{{ formatTagCountDelta(tagCountDelta) }}</a-tag
              >
              <a-tag size="small" :color="promptRelationColor">
                {{ promptRelation }}
              </a-tag>
            </div>
          </a-card>

          <a-card title="提示词对比" size="small" style="margin-bottom: 12px">
            <div class="compare-grid">
              <div class="compare-pane">
                <div class="pane-title">
                  左侧 · {{ selectedLeft.prompt_name || '未记录提示词' }}
                  <span v-if="selectedLeft.prompt_version" class="prompt-version"
                    >（Prompt {{ selectedLeft.prompt_version }}）</span
                  >
                </div>
                <pre v-if="selectedLeft.prompt_text" class="prompt-code">{{
                  selectedLeft.prompt_text
                }}</pre>
                <div v-else class="compare-missing">
                  {{
                    selectedLeft.prompt_version
                      ? '未找到该提示词的原文（可能提示词快照缺失或来自更早版本）'
                      : '该记录未记录提示词版本'
                  }}
                </div>
              </div>
              <div class="compare-pane">
                <div class="pane-title">
                  右侧 · {{ selectedRight.prompt_name || '未记录提示词' }}
                  <span v-if="selectedRight.prompt_version" class="prompt-version"
                    >（Prompt {{ selectedRight.prompt_version }}）</span
                  >
                </div>
                <pre v-if="selectedRight.prompt_text" class="prompt-code">{{
                  selectedRight.prompt_text
                }}</pre>
                <div v-else class="compare-missing">
                  {{
                    selectedRight.prompt_version
                      ? '未找到该提示词的原文（可能提示词快照缺失或来自更早版本）'
                      : '该记录未记录提示词版本'
                  }}
                </div>
              </div>
            </div>
          </a-card>

          <a-card title="标签对比" size="small" style="margin-bottom: 12px">
            <template #extra>
              <span class="tag-legend">
                <a-tag size="small" color="arcoblue">共同标签</a-tag>
                <a-tag size="small" color="green">仅左侧</a-tag>
                <a-tag size="small" color="orangered">仅右侧</a-tag>
              </span>
            </template>
            <div v-if="tagDiff" class="tag-diff-overview">
              <a-tag size="small" color="arcoblue">共同 {{ tagDiff.common.length }}</a-tag>
              <a-tag size="small" color="green">仅左侧 {{ tagDiff.onlyLeft.length }}</a-tag>
              <a-tag size="small" color="orangered">仅右侧 {{ tagDiff.onlyRight.length }}</a-tag>
            </div>
            <div class="compare-grid">
              <div class="compare-pane">
                <div class="pane-title">左侧 · {{ leftTags.length }} 个标签</div>
                <div v-if="selectedLeft.error" class="compare-error-text">
                  {{ selectedLeft.error }}
                </div>
                <div v-else-if="leftTags.length" class="tag-list">
                  <a-tag
                    v-for="name in leftTags"
                    :key="name"
                    size="small"
                    :color="tagColor('left', name)"
                    style="margin: 1px"
                  >
                    {{ name }}
                  </a-tag>
                </div>
                <a-empty v-else description="无标签" />
              </div>
              <div class="compare-pane">
                <div class="pane-title">右侧 · {{ rightTags.length }} 个标签</div>
                <div v-if="selectedRight.error" class="compare-error-text">
                  {{ selectedRight.error }}
                </div>
                <div v-else-if="rightTags.length" class="tag-list">
                  <a-tag
                    v-for="name in rightTags"
                    :key="name"
                    size="small"
                    :color="tagColor('right', name)"
                    style="margin: 1px"
                  >
                    {{ name }}
                  </a-tag>
                </div>
                <a-empty v-else description="无标签" />
              </div>
            </div>

            <div v-if="categoryKeys.length" class="category-compare">
              <div class="category-row category-head">
                <span>类别</span>
                <span>左侧</span>
                <span>右侧</span>
                <span>右侧 − 左侧</span>
              </div>
              <div v-for="category in categoryKeys" :key="category" class="category-row">
                <span>
                  <a-tag size="small">{{ categoryLabel(category) }}</a-tag>
                </span>
                <span>{{ categoryCount(selectedLeft, category) }}</span>
                <span>{{ categoryCount(selectedRight, category) }}</span>
                <span>{{ formatSignedNumber(categoryDelta(category)) }}</span>
              </div>
            </div>
          </a-card>

          <a-card title="解析结果对比" size="small" style="margin-bottom: 12px">
            <div class="compare-grid">
              <div class="compare-pane">
                <div class="pane-title">左侧 · #{{ selectedLeft.id }}</div>
                <div v-if="selectedLeft.error" class="compare-error-text">
                  {{ selectedLeft.error }}
                </div>
                <pre v-else-if="selectedLeft.parsed_response" class="response-code">{{
                  prettyJson(selectedLeft.parsed_response)
                }}</pre>
                <a-empty v-else description="无解析结果" />
              </div>
              <div class="compare-pane">
                <div class="pane-title">右侧 · #{{ selectedRight.id }}</div>
                <div v-if="selectedRight.error" class="compare-error-text">
                  {{ selectedRight.error }}
                </div>
                <pre v-else-if="selectedRight.parsed_response" class="response-code">{{
                  prettyJson(selectedRight.parsed_response)
                }}</pre>
                <a-empty v-else description="无解析结果" />
              </div>
            </div>
          </a-card>
        </template>

        <a-card v-if="props.data.time_comparison.length" title="全部记录耗时" size="small">
          <div class="time-list">
            <div
              v-for="(item, idx) in props.data.time_comparison"
              :key="item.analysis_id"
              class="time-item"
              :class="{
                'is-left': item.analysis_id === leftId,
                'is-right': item.analysis_id === rightId,
              }"
            >
              <div class="time-model">#{{ idx + 1 }} {{ item.model_name }}</div>
              <div class="time-date">{{ formatDate(item.created_at) }}</div>
              <a-tag :color="item.processing_time_ms ? 'green' : 'gray'" size="small">
                {{ formatMs(item.processing_time_ms) }}
              </a-tag>
            </div>
          </div>
        </a-card>
      </template>
    </a-spin>
  </a-modal>
</template>

<style scoped>
.compare-thumbnail {
  text-align: center;
  margin-bottom: 14px;
}

.compare-thumbnail img {
  max-height: 160px;
  border-radius: var(--radius-md);
}

.compare-picker {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.picker-side {
  flex: 1 1 280px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.picker-label {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--ink-2);
  white-space: nowrap;
}

.picker-side :deep(.arco-select) {
  flex: 1;
  min-width: 0;
}

.picker-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--ink-3);
}

.compare-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}

.compare-pane {
  min-width: 0;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
}

.pane-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
  margin-bottom: 6px;
  overflow-wrap: anywhere;
}

.meta-line {
  font-size: 12px;
  line-height: 1.8;
  color: var(--ink-2);
  overflow-wrap: anywhere;
}

.nowrap {
  white-space: nowrap;
}

.prompt-version {
  font-weight: 400;
  color: var(--ink-3);
}

.summary-chips,
.tag-diff-overview,
.tag-legend {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  align-items: center;
}

.summary-chips {
  margin-top: 10px;
}

.tag-diff-overview {
  margin-bottom: 8px;
}

.prompt-code,
.response-code {
  margin: 0;
  padding: 8px;
  max-height: 260px;
  overflow: auto;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  color: var(--ink-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.response-code {
  max-height: 340px;
}

.compare-missing {
  padding: 8px;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  color: var(--ink-3);
  font-size: 12px;
}

.compare-error-text {
  padding: 8px;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  color: var(--seal);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
}

.category-compare {
  margin-top: 12px;
  border-top: 1px solid var(--line);
  padding-top: 8px;
}

.category-row {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(50px, 0.7fr) minmax(50px, 0.7fr) minmax(90px, 0.9fr);
  gap: 8px;
  align-items: center;
  padding: 4px 0;
  font-size: 12px;
  color: var(--ink-2);
}

.category-head {
  color: var(--ink-3);
  font-weight: 600;
}

.time-list {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.time-item {
  flex: 1 1 150px;
  min-width: 0;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
  text-align: center;
}

.time-item.is-left {
  border-color: var(--pine);
}

.time-item.is-right {
  border-color: var(--seal);
}

.time-model {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
  overflow-wrap: anywhere;
}

.time-date {
  margin: 2px 0;
  font-size: 11px;
  color: var(--ink-3);
  white-space: nowrap;
}

@media (max-width: 720px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}
</style>
