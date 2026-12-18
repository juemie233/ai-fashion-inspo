<script setup lang="ts">
/** 视频关键帧缩略图列表：展示时间戳、AI 分析帧标记与帧级标签；点击可定位视频时间点。 */

import { computed, onMounted, ref, watch } from 'vue'
import { fetchKeyframes, type KeyframeAnalysisInfo, type KeyframeItem } from '@/api/keyframes'
import { formatVideoTimestamp } from '@/utils/format'

const props = defineProps<{
  /** 素材 ID（视频素材才有关键帧） */
  inspirationId: string
  /** 分析状态刷新键：重分析完成后变化时重新拉取帧级分析标记 */
  refreshKey?: string | number
}>()

const emit = defineEmits<{
  /** 请求父级播放器跳转到指定时间点（秒） */
  (e: 'seek', seconds: number): void
}>()

/** 关键帧详情（后端旧响应可能只有 frames URL 列表，走 fallback 生成） */
const rawItems = ref<KeyframeItem[]>([])
/** 兼容旧接口的帧 URL 列表 */
const frames = ref<string[]>([])
/** 最近一次已应用视频分析摘要 */
const analysis = ref<KeyframeAnalysisInfo | null>(null)
/** 加载中 */
const loading = ref(false)

/** 请求序号，防止素材快速切换时旧响应覆盖新数据 */
let loadSeq = 0

const items = computed<KeyframeItem[]>(() => {
  if (rawItems.value.length > 0) return rawItems.value
  return frames.value.map((url, index) => ({
    name: url.split('/').pop() || `frame_${index + 1}`,
    url,
    timestamp_seconds: null,
    in_analysis: false,
    analysis_frame_index: null,
    analysis_status: null,
    tags: [],
    error: null,
  }))
})

/** 实际参与最近一次 AI 分析的帧（按分析帧序号排序） */
const analyzedItems = computed(() =>
  items.value
    .filter((item) => item.in_analysis)
    .sort(
      (a, b) =>
        (a.analysis_frame_index ?? Number.MAX_SAFE_INTEGER) -
        (b.analysis_frame_index ?? Number.MAX_SAFE_INTEGER),
    ),
)

/** 加载关键帧列表（后端首次访问会懒提取，视频较长时可能稍慢） */
async function load(id: string) {
  if (!id) return
  const seq = ++loadSeq
  loading.value = true
  try {
    const data = await fetchKeyframes(id)
    if (seq !== loadSeq) return // 已有更新的请求，丢弃过期响应
    frames.value = data.frames || []
    rawItems.value = data.items || []
    analysis.value = data.analysis || null
  } catch {
    if (seq === loadSeq) {
      // 提取失败静默降级，不打断详情页
      frames.value = []
      rawItems.value = []
      analysis.value = null
    }
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

onMounted(() => load(props.inspirationId))

watch(
  () => props.inspirationId,
  (id) => load(id),
)

watch(
  () => props.refreshKey,
  () => load(props.inspirationId),
)

/** 点击缩略图：有视频时间戳则定位播放；无时间戳时退化为新标签页打开原帧 */
function handleFrameClick(item: KeyframeItem) {
  if (item.timestamp_seconds != null) {
    emit('seek', item.timestamp_seconds)
  } else {
    window.open(item.url, '_blank', 'noopener,noreferrer')
  }
}

/** 点击帧级标签：定位到该帧对应的视频时间点 */
function seekToFrame(item: KeyframeItem) {
  if (item.timestamp_seconds != null) {
    emit('seek', item.timestamp_seconds)
  }
}

/** 帧级标签排序：置信度高的在前，便于快速定位主要标签 */
function sortedFrameTags(item: KeyframeItem) {
  return [...item.tags].sort((a, b) => b.confidence - a.confidence)
}
</script>

<template>
  <div v-if="loading || items.length > 0" class="keyframes-section">
    <h4>
      关键帧<span v-if="items.length > 0" class="keyframe-count">（{{ items.length }} 帧）</span>
    </h4>
    <a-skeleton v-if="loading" :loading="loading" :rows="2" active />
    <template v-else>
      <div class="keyframe-strip">
        <div
          v-for="item in items"
          :key="item.url"
          class="keyframe-item"
          :class="{
            'in-analysis': item.in_analysis,
            'analysis-failed': item.analysis_status === 'failed',
          }"
        >
          <img
            :src="item.url"
            :alt="`视频关键帧 ${item.name}`"
            class="keyframe-thumb"
            loading="lazy"
            :title="
              item.timestamp_seconds != null
                ? `点击跳转到视频 ${formatVideoTimestamp(item.timestamp_seconds)}`
                : '打开原始帧'
            "
            @click="handleFrameClick(item)"
          />
          <span v-if="item.timestamp_seconds != null" class="keyframe-time">
            {{ formatVideoTimestamp(item.timestamp_seconds) }}
          </span>
          <span
            v-if="item.in_analysis"
            class="keyframe-analysis-badge"
            :class="{ failed: item.analysis_status === 'failed' }"
          >
            {{
              item.analysis_status === 'failed'
                ? '分析失败'
                : `AI 分析帧 ${item.analysis_frame_index ?? ''}`
            }}
          </span>
        </div>
      </div>

      <!-- 帧级分析：展示哪一帧支撑哪个标签；点击标签定位到视频时间点 -->
      <div v-if="analyzedItems.length > 0" class="keyframe-analysis">
        <div class="analysis-head">
          <h5>AI 分析帧标签</h5>
          <span class="analysis-summary">
            {{ analysis?.frame_count ?? analyzedItems.length }} 帧参与分析
            <template v-if="analysis">
              · {{ analysis.success_count }} 帧成功
              <template v-if="analysis.failed_count > 0">
                · {{ analysis.failed_count }} 帧失败
              </template>
            </template>
            · 点击标签定位视频
          </span>
        </div>
        <div
          v-for="item in analyzedItems"
          :key="`analysis-${item.name}`"
          class="analysis-frame-row"
        >
          <div class="analysis-frame-meta">
            <span class="analysis-frame-index"> 帧 {{ item.analysis_frame_index ?? '-' }} </span>
            <a
              v-if="item.timestamp_seconds != null"
              class="analysis-frame-time"
              title="定位到该帧时间点"
              @click="seekToFrame(item)"
            >
              {{ formatVideoTimestamp(item.timestamp_seconds) }}
            </a>
            <span v-else class="analysis-frame-time muted">时间未知</span>
          </div>
          <span v-if="item.analysis_status === 'failed'" class="analysis-frame-error">
            分析失败{{ item.error ? `：${item.error}` : '' }}
          </span>
          <div v-else-if="item.tags.length > 0" class="analysis-frame-tags">
            <span
              v-for="tag in sortedFrameTags(item)"
              :key="`${item.name}-${tag.name}`"
              class="frame-tag-chip"
              :title="`点击定位到 ${formatVideoTimestamp(item.timestamp_seconds)}（置信度 ${Math.round(tag.confidence * 100)}%）`"
              @click="seekToFrame(item)"
            >
              {{ tag.name }}
              <span class="frame-tag-confidence">{{ Math.round(tag.confidence * 100) }}%</span>
            </span>
          </div>
          <span v-else class="analysis-frame-empty">该帧无标签</span>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.keyframes-section {
  margin-top: 16px;
}

.keyframes-section h4 {
  margin-bottom: 12px;
  font-size: 16px;
}

.keyframe-count {
  font-size: 12px;
  color: var(--ink-3);
  font-weight: normal;
}

/* 横向滚动条带：帧多时不换行，横向滚动浏览 */
.keyframe-strip {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 8px;
}

.keyframe-item {
  position: relative;
  flex-shrink: 0;
}

.keyframe-thumb {
  height: 120px;
  display: block;
  border-radius: var(--radius-md);
  cursor: pointer;
  background: var(--sheet-2);
  object-fit: cover;
  border: 2px solid transparent;
}

.keyframe-item.in-analysis .keyframe-thumb {
  border-color: var(--pine, var(--color-primary-light-4));
}

.keyframe-item.analysis-failed .keyframe-thumb {
  border-color: var(--seal, rgb(var(--danger-6)));
}

.keyframe-time {
  position: absolute;
  left: 4px;
  bottom: 4px;
  padding: 1px 5px;
  border-radius: 2px;
  background: rgba(0, 0, 0, 0.62);
  color: #fff;
  font-size: 11px;
  line-height: 1.4;
  pointer-events: none;
}

.keyframe-analysis-badge {
  position: absolute;
  top: 4px;
  left: 4px;
  padding: 1px 5px;
  border-radius: 2px;
  background: var(--pine, var(--color-primary-light-4));
  color: #fff;
  font-size: 10px;
  line-height: 1.4;
  pointer-events: none;
}

.keyframe-analysis-badge.failed {
  background: var(--seal, rgb(var(--danger-6)));
}

.keyframe-analysis {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--sheet);
}

.analysis-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.analysis-head h5 {
  margin: 0;
  font-size: 14px;
}

.analysis-summary {
  font-size: 12px;
  color: var(--ink-3);
}

.analysis-frame-row {
  padding: 8px 0;
  border-top: 1px dashed var(--line);
}

.analysis-frame-row:first-of-type {
  border-top: none;
  padding-top: 0;
}

.analysis-frame-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 12px;
}

.analysis-frame-index {
  font-weight: 600;
}

.analysis-frame-time {
  color: var(--color-primary-light-4);
  cursor: pointer;
}

.analysis-frame-time.muted {
  color: var(--ink-3);
  cursor: default;
}

.analysis-frame-error {
  font-size: 12px;
  color: var(--seal, rgb(var(--danger-6)));
}

.analysis-frame-empty {
  font-size: 12px;
  color: var(--ink-3);
}

.analysis-frame-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.frame-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--sheet-2);
  font-size: 12px;
  cursor: pointer;
}

.frame-tag-chip:hover {
  border-color: var(--color-primary-light-4);
}

.frame-tag-confidence {
  font-size: 11px;
  color: var(--ink-3);
}
</style>
