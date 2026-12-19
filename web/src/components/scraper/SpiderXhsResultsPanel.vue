<script setup lang="ts">
/** Spider_XHS 采集结果浏览与审查面板：本批素材缩略图网格 + 质量状态筛选 +
 * 勾选 + 移入垃圾桶 + 提交质量审核 + 提交 AI 标签分析。
 *
 * 图片网格复用 common/DensityImageGrid + ThumbCard + LoadMoreBar；
 * AI 标签分析按钮只提交已通过质量审查的素材，后端还会再校验一次。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useRouter } from 'vue-router'
import { TRASH_REASON_OPTIONS, getFileUrl, type TrashReason } from '@/api/inspirations'
import { openInspiration } from '@/utils/openInspiration'
import { formatDate } from '@/utils/format'
import DensityImageGrid from '@/components/common/DensityImageGrid.vue'
import ThumbCard from '@/components/common/ThumbCard.vue'
import LoadMoreBar from '@/components/common/LoadMoreBar.vue'
import AsyncState from '@/components/common/AsyncState.vue'
import { DENSITY_FIXED_COLUMNS, type GridDensity } from '@/constants/gridDensity'
import { useSpiderXhsResults, type SpiderXhsResultFilter } from '@/composables/useSpiderXhsResults'
import type { SpiderXhsResultItem } from '@/types/scraper'

const props = defineProps<{ taskId: number }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const router = useRouter()
const reason = ref<TrashReason>('质量差')
const DENSITY_STORAGE_KEY = 'spider-xhs-results-density'
const GRID_COLUMNS = DENSITY_FIXED_COLUMNS
const density = ref<GridDensity>(
  (localStorage.getItem(DENSITY_STORAGE_KEY) as GridDensity | null) ?? 'comfortable',
)
watch(density, (value) => localStorage.setItem(DENSITY_STORAGE_KEY, value))

const {
  task,
  batchId,
  items,
  total,
  counts,
  authors,
  filter,
  authorFilter,
  loading,
  error,
  acting,
  selectedIds,
  selectedItems,
  selectedLive,
  selectedPending,
  selectedApproved,
  open,
  reload,
  setFilter,
  setAuthor,
  loadMore,
  toggleSelect,
  selectAllLoaded,
  trashSelected,
  submitQualityCheck,
  submitAnalysis,
} = useSpiderXhsResults()

watch(
  () => props.taskId,
  (id) => void open(id),
  { immediate: true },
)

const filterOptions: { label: string; value: SpiderXhsResultFilter }[] = [
  { label: '全部', value: 'all' },
  { label: '待审核', value: 'pending' },
  { label: '已通过', value: 'approved' },
  { label: '已拒绝', value: 'rejected' },
  { label: '垃圾桶', value: 'trash' },
  { label: '已彻底删除', value: 'gone' },
]

const selectedCount = computed(() => selectedIds.value.size)
const qualityTargetIds = computed(() =>
  selectedCount.value > 0 ? selectedPending.value.map((item) => item.id) : undefined,
)
const qualityTargetCount = computed(() =>
  selectedCount.value > 0 ? selectedPending.value.length : counts.value.pending,
)
const analyzeTargetIds = computed(() =>
  selectedCount.value > 0 ? selectedApproved.value.map((item) => item.id) : undefined,
)
const analyzeTargetCount = computed(() =>
  selectedCount.value > 0 ? selectedApproved.value.length : counts.value.approved,
)
const canAnalyze = computed(() =>
  selectedCount.value === 0 ? counts.value.approved > 0 : selectedApproved.value.length > 0,
)

function allLoadedSelected(): boolean {
  const selectable = items.value.filter((item) => item.state !== 'gone')
  return selectable.length > 0 && selectable.every((item) => selectedIds.value.has(item.id))
}

function openDetail(id: string) {
  openInspiration(router, id)
}

function previewSrc(item: SpiderXhsResultItem): string {
  if (item.media_type === 'video') {
    return getFileUrl(item.thumbnail_path || item.file_path || '')
  }
  return getFileUrl(item.file_path || item.thumbnail_path || '')
}

function stateTag(item: SpiderXhsResultItem): { text: string; color: string } | null {
  if (item.state === 'trash') {
    return { text: `垃圾桶 · ${item.trash_reason || '其他'}`, color: 'orange' }
  }
  if (item.state === 'approved') return { text: '已通过', color: 'green' }
  if (item.state === 'rejected') return { text: '已拒绝', color: 'red' }
  if (item.state === 'pending') return { text: '待审核', color: 'gray' }
  return null
}

async function onQualityCheck() {
  if (qualityTargetCount.value <= 0) {
    Message.info('没有待质量审核的素材')
    return
  }
  await submitQualityCheck(qualityTargetIds.value)
}

async function onAnalyze() {
  if (analyzeTargetCount.value <= 0) {
    Message.warning(
      selectedCount.value === 0
        ? '本批还没有通过质量审查的素材，请先完成质量审核'
        : '所选素材中没有通过质量审查的素材',
    )
    return
  }
  await submitAnalysis(analyzeTargetIds.value)
}
</script>

<template>
  <div class="spider-results">
    <div class="sr-head">
      <div class="sr-title">
        本批素材
        <span class="sr-meta">
          共 <b>{{ counts.total }}</b> 条 · 在库 <b>{{ counts.live }}</b> · 待审核
          <b>{{ counts.pending }}</b> · 已通过 <b>{{ counts.approved }}</b> · 已拒绝
          <b>{{ counts.rejected }}</b> · 垃圾桶 <b>{{ counts.trash }}</b>
        </span>
      </div>
      <div class="sr-head-actions">
        <span v-if="task" class="sr-meta">
          任务 #{{ task.id }} · {{ formatDate(task.created_at) }} · 模式 {{ task.mode }} · 导入
          {{ task.imported }} 条
          <template v-if="task.failed">（失败 {{ task.failed }}）</template>
        </span>
        <span v-if="batchId" class="sr-batch">批次 {{ batchId }}</span>
        <a-button size="mini" :loading="loading" @click="reload()">刷新</a-button>
        <a-button size="mini" @click="emit('close')">收起</a-button>
      </div>
    </div>

    <div class="sr-filter">
      <a-radio-group
        :model-value="filter"
        type="button"
        size="mini"
        @change="(v: unknown) => setFilter(v as SpiderXhsResultFilter)"
      >
        <a-radio-button v-for="opt in filterOptions" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </a-radio-button>
      </a-radio-group>
      <a-select
        :model-value="authorFilter"
        :options="[
          { label: '全部博主', value: '' },
          ...authors.map((a) => ({ label: `${a.name}（${a.count}）`, value: a.name })),
        ]"
        size="mini"
        style="width: 160px"
        @change="(v: unknown) => setAuthor((v as string) ?? '')"
      />
    </div>

    <AsyncState
      :loading="loading"
      :error="error"
      :empty="!items.length"
      empty-text="当前筛选下没有素材（换一个筛选口径看看）"
      loading-text="加载本批素材..."
      @retry="reload()"
    >
      <DensityImageGrid v-model:density="density" :columns="GRID_COLUMNS">
        <template #header-left>
          <a-button size="mini" @click="selectAllLoaded">
            {{ allLoadedSelected() ? '取消全选' : '全选已加载' }}
          </a-button>
          <span class="sr-meta">已选 {{ selectedItems.length }}</span>
          <a-select
            v-model="reason"
            :options="TRASH_REASON_OPTIONS"
            size="mini"
            style="width: 110px"
          />
          <a-popconfirm
            :content="`确定把选中的 ${selectedLive.length} 个素材移入垃圾桶？（可在垃圾桶还原）`"
            :disabled="selectedLive.length === 0"
            @ok="trashSelected(reason)"
          >
            <a-button
              size="mini"
              type="outline"
              status="warning"
              :disabled="!selectedLive.length"
              :loading="acting"
            >
              移入垃圾桶<template v-if="selectedLive.length"
                >（{{ selectedLive.length }}）</template
              >
            </a-button>
          </a-popconfirm>
          <a-popconfirm
            :content="`为本批 ${qualityTargetCount} 个待审核素材提交质量审核？审核完成后才能提交 AI 标签分析。`"
            :disabled="qualityTargetCount <= 0"
            @ok="onQualityCheck"
          >
            <a-button
              size="mini"
              type="outline"
              status="warning"
              :disabled="qualityTargetCount <= 0"
              :loading="acting"
            >
              质量审核<template v-if="qualityTargetCount">（{{ qualityTargetCount }}）</template>
            </a-button>
          </a-popconfirm>
          <a-popconfirm
            content="仅提交已通过质量审查的素材到 AI 标签分析；待审核/已拒绝的素材会自动跳过。"
            :disabled="!canAnalyze || analyzeTargetCount <= 0"
            @ok="onAnalyze"
          >
            <a-button
              size="mini"
              type="primary"
              :disabled="!canAnalyze || analyzeTargetCount <= 0"
              :loading="acting"
            >
              提交 AI 标签分析<template v-if="analyzeTargetCount"
                >（{{ analyzeTargetCount }}）</template
              >
            </a-button>
          </a-popconfirm>
        </template>

        <div
          v-for="item in items"
          :key="item.id"
          class="sr-cell"
          @click="item.state !== 'gone' && toggleSelect(item.id)"
        >
          <ThumbCard
            v-if="item.state !== 'gone'"
            :src="getFileUrl(item.thumbnail_path || item.file_path || '')"
            :video-src="
              item.media_type === 'video' && !item.thumbnail_path
                ? getFileUrl(item.file_path || '')
                : undefined
            "
            :alt="item.caption || item.author || 'Spider_XHS 素材'"
            :selected="selectedIds.has(item.id)"
            :hover-src="previewSrc(item)"
          >
            <template #extra>
              <div class="sr-check">
                <a-checkbox :model-value="selectedIds.has(item.id)" size="small" />
              </div>
              <a-tag
                v-if="stateTag(item)"
                class="sr-tag"
                size="small"
                :color="stateTag(item)!.color"
              >
                {{ stateTag(item)!.text }}
              </a-tag>
              <a-button class="sr-open" size="mini" type="text" @click.stop="openDetail(item.id)">
                查看详情
              </a-button>
            </template>
            <template #footer>
              <div class="sr-caption" :title="item.caption">
                <b>{{ item.author || '未知博主' }}</b> · {{ item.caption || '（无正文）' }}
              </div>
            </template>
          </ThumbCard>

          <div v-else class="sr-gone">
            <div class="sr-gone-mark">已彻底删除</div>
            <div class="sr-gone-meta">{{ item.id }}</div>
          </div>
        </div>
      </DensityImageGrid>

      <LoadMoreBar :loading="loading" :loaded="items.length" :total="total" @load-more="loadMore" />
    </AsyncState>
  </div>
</template>

<style scoped>
.spider-results {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--neutral-soft);
  overflow-x: hidden;
}
.sr-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  flex-wrap: wrap;
  min-width: 0;
}
.sr-title {
  font-size: 14px;
  font-weight: 600;
}
.sr-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.sr-meta {
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 400;
  margin-left: 6px;
}
.sr-batch {
  color: var(--ink-3);
  font-size: 12px;
  word-break: break-all;
}
.sr-filter {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 10px;
}
.sr-cell {
  min-width: 0;
  cursor: pointer;
}
.sr-check {
  position: absolute;
  top: 4px;
  right: 4px;
}
.sr-tag {
  position: absolute;
  top: 4px;
  left: 4px;
  max-width: calc(100% - 40px);
  overflow: hidden;
}
.sr-open {
  position: absolute;
  bottom: 4px;
  left: 4px;
  opacity: 0;
  transition: opacity 0.15s;
  background: var(--glass);
}
.sr-cell:hover .sr-open {
  opacity: 1;
}
.sr-caption {
  padding: 4px 6px;
  font-size: 11px;
  color: var(--ink-2);
  line-height: 1.35;
  max-height: 32px;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  word-break: break-all;
}
.sr-gone {
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius-md);
  background: var(--neutral-soft);
  min-height: 120px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 4px;
  text-align: center;
  min-width: 0;
}
.sr-gone-mark {
  color: var(--ink-3);
  font-size: 12px;
  font-weight: 600;
}
.sr-gone-meta {
  color: var(--ink-3);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
