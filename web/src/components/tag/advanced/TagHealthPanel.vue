<script setup lang="ts">
/** 健康度面板：评分卡 + 四类问题明细 + 一键操作（扫描 / 分页 / 批量编辑 / 删除 / 重复对合并）。 */

import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatDateTime } from '@/utils/format'
import { asHealthResult, fetchHealthIssue, scanHealth } from '@/api/tagAdvanced'
import { batchDeleteTags, fetchTagsGrouped, type TagCategoryGroup } from '@/api/tags'
import { CATEGORY_LABELS, SOURCE_LABELS } from '@/constants/tag'
import { useTagAnalysisTask } from '@/composables/useTagAnalysisTask'
import { useTagSelection } from '@/composables/useTagSelection'
import { useTagEvents } from '@/composables/useTagEvents'
import TagBatchEditModal from '@/components/tag/TagBatchEditModal.vue'
import TagBatchMergeModal from '@/components/tag/TagBatchMergeModal.vue'
import TagDuplicateCompareModal from '@/components/tag/TagDuplicateCompareModal.vue'
import {
  HEALTH_ISSUE_LABELS,
  type CategoryStat,
  type DuplicateIssuePair,
  type HealthIssueItem,
  type HealthIssueType,
  type HealthScanResult,
} from '@/types/tagAdvanced'

// ── 状态 ──
const score = ref<number | null>(null)
/** 类别级健康概览（类别名 → 指标），由扫描结果写入 */
const categoryStats = ref<Record<string, CategoryStat>>({})
/** 长尾率超过该阈值的类别提示「建议治理」 */
const LONG_TAIL_WARN = 0.7
const issueCounts = ref<Record<HealthIssueType, number>>({
  orphan: 0,
  low_frequency: 0,
  low_quality_name: 0,
  duplicate: 0,
  noncompliant: 0,
})
const scannedAt = ref('')
const activeIssueType = ref<HealthIssueType>('orphan')
const items = ref<HealthIssueItem[]>([])
const duplicatePairs = ref<DuplicateIssuePair[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(50)
const loadingDetail = ref(false)
/** 多选状态（Set 内部存储；selectedKeys 供 Arco 表格使用） */
const { selectedIds, selectedKeys, setFromKeys, clear: clearSelection, hasAny } = useTagSelection()
const { onTagChanged, notifyTagChanged } = useTagEvents()
/** 批量编辑表单弹窗 */
const batchEditFormVisible = ref(false)
/** 当前送入批量编辑表单的标签（勾选行的快照） */
const batchEditTags = ref<HealthIssueItem[]>([])

const ISSUE_TYPES: HealthIssueType[] = [
  'orphan',
  'low_frequency',
  'low_quality_name',
  'duplicate',
  'noncompliant',
]

/** 健康度扫描任务：提交 → 轮询 → 写入评分/计数 */
const {
  run: runScan,
  running,
  stopPolling,
} = useTagAnalysisTask<HealthScanResult>({
  submit: () => scanHealth(0.75),
  transform: asHealthResult,
  onDone: (r) => {
    score.value = r.score
    scannedAt.value = r.scanned_at
    categoryStats.value = r.category_stats ?? {}
    for (const t of ISSUE_TYPES) {
      issueCounts.value[t] = r.issues[t]?.count ?? 0
    }
    Message.success(`健康度扫描完成：${r.total} 个标签，评分 ${r.score}`)
    loadIssue(activeIssueType.value, 1)
  },
  onError: (e) => Message.error(getApiErrorMessage(e, '提交扫描任务失败')),
})

const isDuplicate = computed(() => activeIssueType.value === 'duplicate')

/** 类别概览行（按扫描结果返回的标签总数降序） */
const categoryRows = computed(() =>
  Object.entries(categoryStats.value).map(([category, s]) => ({ category, ...s })),
)

/** 比例值（0~1）转百分比文案 */
function percent(v: number): string {
  return `${(v * 100).toFixed(1)}%`
}

/** 类别长尾率是否需要「建议治理」提示 */
function needsGovern(s: CategoryStat): boolean {
  return s.long_tail_rate > LONG_TAIL_WARN
}

function scoreColor(s: number): string {
  if (s >= 85) return 'var(--jade)'
  if (s >= 60) return 'var(--amber)'
  return 'var(--seal)'
}

/** 加载某问题类型的明细（分页） */
async function loadIssue(type: HealthIssueType, p = 1) {
  loadingDetail.value = true
  try {
    const data = await fetchHealthIssue(type, p, pageSize.value)
    page.value = data.page
    total.value = data.total
    if (type === 'duplicate') {
      duplicatePairs.value = data.items as DuplicateIssuePair[]
      items.value = []
    } else {
      items.value = data.items as HealthIssueItem[]
      duplicatePairs.value = []
    }
    clearSelection()
  } catch (e) {
    Message.error(getApiErrorMessage(e, '加载健康度明细失败'))
  } finally {
    loadingDetail.value = false
  }
}

function onIssueTypeClick(type: HealthIssueType) {
  activeIssueType.value = type
  loadIssue(type, 1)
}

function onPageChange(p: number) {
  loadIssue(activeIssueType.value, p)
}

// ── 操作 ──

/** 删除勾选的标签（孤儿/低频/低质命名） */
async function deleteSelected() {
  if (!hasAny.value) {
    Message.warning('请先勾选标签')
    return
  }
  const ids = Array.from(selectedIds.value)
  Modal.confirm({
    title: '确认删除',
    content: `确定删除选中的 ${ids.length} 个标签吗？操作会写入历史记录，可回滚。`,
    onOk: async () => {
      try {
        await batchDeleteTags(ids)
        Message.success('已删除')
        notifyTagChanged({ type: 'deleted', tagIds: ids })
      } catch (e) {
        Message.error(getApiErrorMessage(e, '删除失败'))
      }
    },
  })
}

/** 把勾选标签送入批量编辑表单弹窗（逐行直接改名/改类别） */
function editSelected() {
  const ids = selectedIds.value
  const picked = items.value.filter((t) => ids.has(t.id))
  if (!picked.length) {
    Message.warning('请先勾选标签')
    return
  }
  batchEditTags.value = picked
  batchEditFormVisible.value = true
}

/** 疑似重复对：打开图片对比弹窗（合并/重命名在弹窗内完成） */
const compareVisible = ref(false)
const comparePair = ref<DuplicateIssuePair | null>(null)

function openCompare(pair: DuplicateIssuePair) {
  comparePair.value = pair
  compareVisible.value = true
}

// ── 合并到指定标签（不合规命名治理主用：把裸词合并到规范标签）──
const mergeVisible = ref(false)
const mergeGroups = ref<TagCategoryGroup[]>([])
const mergeLoading = ref(false)

/** 打开合并弹窗：懒加载标签分组（目标候选），只加载一次 */
async function openMerge() {
  if (!hasAny.value) {
    Message.warning('请先勾选标签')
    return
  }
  if (!mergeGroups.value.length) {
    mergeLoading.value = true
    try {
      mergeGroups.value = await fetchTagsGrouped()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载标签列表失败'))
      return
    } finally {
      mergeLoading.value = false
    }
  }
  mergeVisible.value = true
}

/** 合并完成：通知标签变更（事件总线会刷新当前问题列表与标签页数据） */
function onMerged() {
  const ids = Array.from(selectedIds.value)
  clearSelection()
  notifyTagChanged({ type: 'merged', tagIds: ids })
}

function onSelectionChange(keys: Array<string | number>) {
  setFromKeys(keys)
}

/** 标签被改名/合并/批量编辑后（来自对比弹窗、批量编辑表单等任意入口），
 *  自动刷新当前问题列表，无需各弹窗逐个回传 @changed。 */
function refreshOnTagChange() {
  loadIssue(activeIssueType.value, page.value)
}

onMounted(() => {
  // 扫描由用户点「开始扫描 / 重新扫描」手动触发：此前每次进入高级管理页
  // 都会自动跑一次健康度任务，重复访问会堆出多条 task_queue 记录。
  onTagChanged(refreshOnTagChange, ['updated', 'merged', 'batch-edited', 'deleted'])
})

onBeforeUnmount(() => {
  stopPolling()
})
</script>

<template>
  <div class="health-panel">
    <!-- 评分卡 + 问题计数 -->
    <div class="health-top">
      <div class="score-card">
        <div class="score-label">健康评分</div>
        <div class="score-value" :style="{ color: scoreColor(score ?? 100) }">
          {{ score ?? '--' }}
        </div>
        <div class="score-sub">
          <template v-if="scannedAt"
            >扫描时间
            <span style="white-space: nowrap">{{ formatDateTime(scannedAt) }}</span></template
          >
          <template v-else>尚未扫描</template>
        </div>
      </div>
      <div
        v-for="t in ISSUE_TYPES"
        :key="t"
        class="issue-chip"
        :class="{ active: activeIssueType === t }"
        @click="onIssueTypeClick(t)"
      >
        <div class="chip-name">{{ HEALTH_ISSUE_LABELS[t] }}</div>
        <div class="chip-count">{{ issueCounts[t] }}</div>
      </div>
      <a-button type="primary" :loading="running" @click="runScan">
        {{ scannedAt ? '重新扫描' : '开始扫描' }}
      </a-button>
    </div>

    <!-- 类别概览：各类别总量/使用/长尾率（长尾率 >70% 标红提示建议治理） -->
    <div v-if="categoryRows.length" class="category-overview">
      <div class="list-header">
        <span class="list-title">类别概览</span>
        <span class="list-total">长尾率 = 使用 1-2 次的标签占比，超过 70% 建议治理</span>
      </div>
      <a-table :data="categoryRows" :pagination="false" size="small" row-key="category">
        <template #columns>
          <a-table-column title="类别" :width="120">
            <template #cell="{ record }">{{
              CATEGORY_LABELS[record.category] ?? record.category
            }}</template>
          </a-table-column>
          <a-table-column title="标签总数" :width="90" align="center" data-index="total" />
          <a-table-column title="使用中" :width="80" align="center" data-index="used" />
          <a-table-column title="未使用" :width="80" align="center" data-index="unused" />
          <a-table-column title="长尾率" :width="170" align="center">
            <template #cell="{ record }">
              <span :style="{ color: needsGovern(record) ? 'var(--seal)' : undefined }">{{
                percent(record.long_tail_rate)
              }}</span>
              <a-tag v-if="needsGovern(record)" color="red" size="small" class="govern-tag"
                >建议治理</a-tag
              >
            </template>
          </a-table-column>
          <a-table-column title="最高频占比" align="center">
            <template #cell="{ record }">{{ percent(record.top_share) }}</template>
          </a-table-column>
        </template>
      </a-table>
    </div>

    <!-- 明细列表 -->
    <div class="health-list">
      <div class="list-header" :class="{ 'list-header--center': isDuplicate }">
        <span class="list-title">{{ HEALTH_ISSUE_LABELS[activeIssueType] }}</span>
        <span class="list-total">共 {{ total }} 条</span>
      </div>

      <a-spin :loading="loadingDetail">
        <!-- 疑似重复对 -->
        <a-table
          v-if="isDuplicate"
          :data="duplicatePairs"
          :pagination="false"
          size="small"
          :row-key="
            (r: DuplicateIssuePair) => `${r.tag_a?.id ?? 'x'}-${r.tag_b?.id ?? 'x'}-${r.similarity}`
          "
          class="dup-table"
        >
          <template #columns>
            <a-table-column title="标签 A" data-index="tag_a.name" align="center" />
            <a-table-column title="标签 B" data-index="tag_b.name" align="center" />
            <a-table-column title="相似度" :width="100" align="center">
              <template #cell="{ record }"> {{ (record.similarity * 100).toFixed(0) }}% </template>
            </a-table-column>
            <a-table-column title="操作" :width="120" align="center">
              <template #cell="{ record }">
                <a-button size="mini" type="text" @click="openCompare(record)"> 图片对比 </a-button>
              </template>
            </a-table-column>
          </template>
        </a-table>

        <!-- 常规问题列表 -->
        <template v-else>
          <a-table
            :data="items"
            :pagination="false"
            size="small"
            row-key="id"
            :row-selection="{ selectedRowKeys: selectedKeys }"
            @selection-change="onSelectionChange"
          >
            <template #columns>
              <a-table-column title="标签名" data-index="name" />
              <a-table-column title="类别" :width="100">
                <template #cell="{ record }">{{
                  CATEGORY_LABELS[record.category] ?? record.category
                }}</template>
              </a-table-column>
              <a-table-column title="来源" :width="100">
                <template #cell="{ record }">{{
                  SOURCE_LABELS[record.source] ?? record.source
                }}</template>
              </a-table-column>
              <a-table-column title="使用次数" :width="90" data-index="usage_count" />
              <a-table-column
                v-if="activeIssueType === 'low_quality_name'"
                title="原因"
                data-index="reason"
              />
              <a-table-column
                v-if="activeIssueType === 'noncompliant'"
                title="原因"
                data-index="reason_label"
              />
            </template>
          </a-table>
          <div class="batch-bar">
            <a-space>
              <a-button size="small" :disabled="!hasAny" @click="editSelected"> 批量编辑 </a-button>
              <a-button
                size="small"
                type="primary"
                :disabled="!hasAny"
                :loading="mergeLoading"
                @click="openMerge"
              >
                合并到…
              </a-button>
              <a-button size="small" status="danger" :disabled="!hasAny" @click="deleteSelected">
                批量删除
              </a-button>
            </a-space>
          </div>
        </template>

        <!-- 分页 -->
        <a-pagination
          v-if="total > pageSize"
          :total="total"
          :page-size="pageSize"
          :current="page"
          show-total
          class="issue-pager"
          @change="onPageChange"
        />
      </a-spin>
    </div>

    <!-- 批量编辑标签（逐行直接改名/改类别；保存后经事件总线自动刷新） -->
    <TagBatchEditModal
      v-model:visible="batchEditFormVisible"
      :tags="batchEditTags"
      initial-mode="inline"
    />

    <!-- 合并到指定标签（不合规命名治理：裸词合并到规范标签；变更后事件总线刷新） -->
    <TagBatchMergeModal
      v-model:show="mergeVisible"
      :selected-ids="selectedIds"
      :groups="mergeGroups"
      @done="onMerged"
    />

    <!-- 疑似重复：图片对比（弹窗内合并/重命名；变更后经事件总线自动刷新） -->
    <TagDuplicateCompareModal v-model:visible="compareVisible" :pair="comparePair" />
  </div>
</template>

<style scoped>
.health-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: 100%;
}
.health-top {
  display: flex;
  align-items: stretch;
  gap: 10px;
  flex-shrink: 0;
  flex-wrap: wrap;
}
.score-card {
  min-width: 140px;
  background: var(--sheet-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 10px 14px;
}
.score-label {
  font-size: 12px;
  color: var(--ink-3);
}
.score-value {
  font-size: 28px;
  font-weight: 700;
  line-height: 1.2;
}
.score-sub {
  font-size: 11px;
  color: var(--ink-3);
}
.issue-chip {
  flex: 1;
  min-width: 110px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 10px 14px;
  cursor: pointer;
  transition: all 0.15s;
}
.issue-chip.active {
  border-color: var(--pine);
  background: var(--sheet-2);
}
.chip-name {
  font-size: 12px;
  color: var(--ink-3);
}
.chip-count {
  font-size: 20px;
  font-weight: 600;
  color: var(--ink);
}
.health-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}
.category-overview {
  flex-shrink: 0;
}
.govern-tag {
  margin-left: 6px;
}
.list-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
/* 疑似重复页：标题与计数整体居中 */
.list-header--center {
  justify-content: center;
}
.list-title {
  font-size: 14px;
  font-weight: 600;
}
.list-total {
  font-size: 12px;
  color: var(--ink-3);
}
.batch-bar {
  margin-top: 8px;
}
.issue-pager {
  margin-top: 12px;
  justify-content: flex-end;
}

/* 疑似重复表格：表头与单元格内容全部居中（Arco 单元格在 scoped 内需 :deep 穿透） */
.dup-table :deep(.arco-table-th),
.dup-table :deep(.arco-table-td) {
  text-align: center !important;
}
.dup-table :deep(.arco-table-cell) {
  justify-content: center;
}
.dup-table :deep(.arco-table-td .arco-btn) {
  display: inline-flex;
}
</style>
