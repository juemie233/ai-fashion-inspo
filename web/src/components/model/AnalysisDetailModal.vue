<script setup lang="ts">
/** 分析详情弹窗：模型信息、提取标签、视频帧级分析（可定位时间点）与 AI 原始响应。 */

import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { formatMs, formatDate, formatVideoTimestamp } from '@/utils/format'
import { CATEGORY_LABELS } from '@/constants/tag'
import type { AnalysisDetail, TagDetail, VideoFrameDetail } from '@/types/analysis'

const router = useRouter()

const props = defineProps<{
  visible: boolean
  loading: boolean
  detail: AnalysisDetail | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
}>()

/** 只展示本次分析提取的标签，不把素材当前标签误当历史输出 */
const displayTags = computed(() => {
  const detail = props.detail
  if (!detail) return []
  return detail.extracted_tags ?? detail.structured_tags ?? detail.tags ?? []
})

/** 视频帧级分析快照（旧日志/图片可能没有） */
const frameDetails = computed(() => props.detail?.frame_details ?? null)

/** 当前详情是否为视频：旧响应可能缺 media_type，带帧快照的也按视频处理 */
const isVideoDetail = computed(
  () => props.detail?.media_type === 'video' || (frameDetails.value?.frames.length ?? 0) > 0,
)

/** 已从标签体系移除的类别（历史快照若残留也不展示） */
const HIDDEN_TAG_CATEGORIES = new Set(['body_part'])

/** 仅视频分析输出的维度，图片详情不展示 */
const VIDEO_ONLY_TAG_CATEGORIES = new Set(['action', 'shot_type', 'scene', 'outfit_change'])

/** 旧 PascalCase 类别归一到 snake_case，避免同一维度分成两行 */
const LEGACY_TAG_CATEGORY_ALIASES: Record<string, string> = {
  Atmosphere: 'atmosphere',
  Expression: 'expression',
  Leg_Posture: 'leg_posture',
}

function canonicalTagCategory(category: string): string {
  return LEGACY_TAG_CATEGORY_ALIASES[category] ?? category
}

/** 按置信度倒序展示单帧标签 */
function sortedFrameTags(frame: VideoFrameDetail) {
  return [...frame.tags].sort((a, b) => b.confidence - a.confidence)
}

/** 点击帧时间/标签：跳转到素材详情页并定位到视频时间点（?t=秒数） */
function locateVideo(timestamp: number | null) {
  if (!props.detail || timestamp == null || !Number.isFinite(timestamp)) return
  void router?.push({
    name: 'detail',
    params: { id: props.detail.inspiration_id },
    query: { t: Math.max(0, timestamp).toFixed(2) },
  })
}

/** 详情标签分类顺序（视频专属维度对图片不展示；旧 PascalCase 已归一合并） */
const baseTagCategories = [
  'style',
  'item_type',
  'color',
  'fit',
  'design_detail',
  'material',
  'item_feature',
  'attribute',
  'outfit',
  'atmosphere',
  'expression',
  'leg_posture',
  'action',
  'shot_type',
  'scene',
  'outfit_change',
]

/** 归组后的可见标签：去掉已废弃类别，图片过滤视频专属类别，历史类别别名合并去重 */
const tagsByCategory = computed(() => {
  const grouped = new Map<string, TagDetail[]>()
  const seen = new Set<string>()
  for (const tag of displayTags.value) {
    const category = canonicalTagCategory(tag.category)
    if (HIDDEN_TAG_CATEGORIES.has(category)) continue
    if (!isVideoDetail.value && VIDEO_ONLY_TAG_CATEGORIES.has(category)) continue
    const key = `${category}\u0000${tag.name}`
    if (seen.has(key)) continue
    seen.add(key)
    const list = grouped.get(category) ?? []
    list.push(tag)
    grouped.set(category, list)
  }
  return grouped
})

/** 详情标签分类顺序：基础类别稳定排序，未登记的新类别追加在末尾避免被静默隐藏 */
const tagCategories = computed(() => {
  const categories = isVideoDetail.value
    ? baseTagCategories
    : baseTagCategories.filter((category) => !VIDEO_ONLY_TAG_CATEGORIES.has(category))
  const known = new Set(categories)
  const extra = [...tagsByCategory.value.keys()].filter((category) => !known.has(category))
  return [...categories, ...extra]
})

function categoryLabel(category: string): string {
  return tagCategoryLabel[category] || CATEGORY_LABELS[category] || category
}

/** 标签分类中文名（snake_case 新体系；历史 PascalCase 类别已归一） */
const tagCategoryLabel: Record<string, string> = {
  style: '风格',
  item_type: '单品类型',
  color: '颜色',
  design_detail: '款式细节',
  material: '面料',
  item_feature: '单品特征',
  fit: '版型',
  attribute: '属性',
  outfit: '穿搭大标签',
  atmosphere: '氛围',
  expression: '表情',
  leg_posture: '腿部姿态',
  action: '动作/步态',
  shot_type: '镜头类型/转场',
  scene: '场景',
  outfit_change: '穿搭变化',
}
</script>

<template>
  <a-modal
    :visible="visible"
    @update:visible="(v: boolean) => emit('update:visible', v)"
    title="分析详情"
    :width="720"
    :footer="false"
    :modal-style="{ maxWidth: '720px' }"
    :mask-closable="true"
  >
    <a-spin :loading="loading">
      <template v-if="detail">
        <a-descriptions :column="2" bordered style="margin-bottom: 16px">
          <a-descriptions-item label="模型">{{ detail.model_name }}</a-descriptions-item>
          <a-descriptions-item label="状态">
            <a-tag :color="detail.status === 'success' ? 'green' : 'red'" size="small">
              {{ detail.status === 'success' ? '成功' : '失败' }}
            </a-tag>
          </a-descriptions-item>
          <a-descriptions-item label="耗时">{{
            formatMs(detail.processing_time_ms)
          }}</a-descriptions-item>
          <a-descriptions-item label="时间">{{
            formatDate(detail.created_at || '')
          }}</a-descriptions-item>
          <a-descriptions-item v-if="detail.error" label="错误信息" :span="2">
            <span style="color: red">{{ detail.error }}</span>
          </a-descriptions-item>
        </a-descriptions>

        <div
          v-if="isVideoDetail && frameDetails && frameDetails.frames.length > 0"
          class="video-frame-analysis"
        >
          <h4 style="margin-bottom: 8px">
            视频帧级分析
            <span class="frame-analysis-hint">点击标签或时间点可定位视频</span>
          </h4>
          <div
            v-for="frame in frameDetails.frames"
            :key="frame.frame_index"
            class="frame-row"
            :class="{ failed: !frame.success }"
          >
            <div class="frame-meta">
              <span class="frame-index">帧 {{ frame.frame_index }}</span>
              <a
                v-if="frame.timestamp_seconds != null"
                class="frame-time"
                title="打开素材详情并定位到该时间点"
                @click="locateVideo(frame.timestamp_seconds)"
              >
                {{ formatVideoTimestamp(frame.timestamp_seconds) }}
              </a>
              <span v-else class="frame-time muted">时间未知</span>
              <span v-if="!frame.success" class="frame-error">
                分析失败{{ frame.error ? `：${frame.error}` : '' }}
              </span>
            </div>
            <div v-if="frame.success && frame.tags.length > 0" class="frame-tags">
              <a-tag
                v-for="tag in sortedFrameTags(frame)"
                :key="`${frame.frame_index}-${tag.name}`"
                size="small"
                class="frame-tag"
                :class="{ clickable: frame.timestamp_seconds != null }"
                :title="
                  frame.timestamp_seconds != null
                    ? `点击定位到视频 ${formatVideoTimestamp(frame.timestamp_seconds)}`
                    : ''
                "
                @click="locateVideo(frame.timestamp_seconds)"
              >
                {{ tag.name }}
                <span class="frame-tag-conf">{{ Math.round(tag.confidence * 100) }}%</span>
              </a-tag>
            </div>
            <span v-else-if="frame.success" class="frame-empty">该帧无标签</span>
          </div>
        </div>

        <div v-if="tagsByCategory.size > 0">
          <h4 style="margin-bottom: 8px">提取的标签</h4>
          <a-space
            v-for="cat in tagCategories"
            :key="cat"
            style="margin-bottom: 8px"
            align="center"
            wrap
          >
            <a-tag color="arcoblue" size="small">{{ categoryLabel(cat) }}</a-tag>
            <template v-for="tag in tagsByCategory.get(cat) ?? []" :key="tag.name">
              <a-tag size="small" style="border-radius: 999px">
                {{ tag.name }}
                <span style="font-size: 11px; color: var(--ink-3); margin-left: 2px">{{
                  tag.confidence
                }}</span>
              </a-tag>
            </template>
            <span
              v-if="!tagsByCategory.get(cat)?.length"
              style="color: var(--ink-3); font-size: 12px"
              >—</span
            >
          </a-space>
        </div>
        <a-empty v-else-if="!detail.error" description="无标签数据" />

        <a-collapse v-if="detail.raw_response" style="margin-top: 16px">
          <a-collapse-item header="AI 原始响应">
            <pre
              style="
                font-size: 12px;
                white-space: pre-wrap;
                word-break: break-all;
                background: var(--sheet-2);
                padding: 12px;
                border-radius: var(--radius-sm);
                margin: 0;
              "
              >{{ detail.raw_response }}</pre>
          </a-collapse-item>
        </a-collapse>
      </template>
    </a-spin>
  </a-modal>
</template>

<style scoped>
.video-frame-analysis {
  margin-bottom: 16px;
}

.frame-analysis-hint {
  margin-left: 8px;
  font-size: 12px;
  font-weight: normal;
  color: var(--ink-3);
}

.frame-row {
  padding: 8px 0;
  border-top: 1px dashed var(--line);
}

.frame-row:first-of-type {
  border-top: none;
}

.frame-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 12px;
}

.frame-index {
  font-weight: 600;
}

.frame-time {
  color: var(--color-primary-light-4);
  cursor: pointer;
}

.frame-time.muted {
  color: var(--ink-3);
  cursor: default;
}

.frame-error {
  color: var(--seal, rgb(var(--danger-6)));
}

.frame-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.frame-tag {
  border-radius: 999px;
}

.frame-tag.clickable {
  cursor: pointer;
}

.frame-tag-conf {
  margin-left: 2px;
  font-size: 11px;
  color: var(--ink-3);
}

.frame-empty {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
