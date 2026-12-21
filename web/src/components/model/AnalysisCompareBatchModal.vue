<script setup lang="ts">
/** 分析记录批量对比弹窗：勾选同一素材的多条记录（不同模型/提示词组合）并排对比。 */
import { computed } from 'vue'
import { getFileUrl } from '@/api/inspirations'
import { formatMs, formatDate } from '@/utils/format'
import type { CompareBatchData, CompareBatchRecord } from '@/types/analysis'

const props = defineProps<{
  visible: boolean
  loading: boolean
  data: CompareBatchData | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
}>()

/** 全部成功记录共有的标签集合 */
const commonTagSet = computed(() => new Set(props.data?.tag_diff?.common ?? []))

/** 是否有可用的标签差异结果：成功记录不足 2 条时后端返回 tag_diff=null */
const tagDiffAvailable = computed(() => props.data?.tag_diff != null)

/** 判断某条记录的某个标签是否为差异标签（非全体共有） */
function isDifferingTag(record: CompareBatchRecord, tagName: string): boolean {
  // tag_diff=null 时不知道哪些标签共有/差异：不能把所有标签都标成差异
  if (!tagDiffAvailable.value) return false
  if (record.status !== 'success') return false
  return !commonTagSet.value.has(tagName)
}

/** 差异标签出现的记录序号描述（如「记录 1、3」） */
function differingWhere(name: string): string {
  const diff = props.data?.tag_diff?.differing.find((d) => d.name === name)
  if (!diff) return ''
  return diff.log_ids
    .map((id) => props.data!.analyses.findIndex((a) => a.id === id) + 1)
    .filter((n) => n > 0)
    .join('、')
}

/** 记录列头副标题：模型 + 提示词名称/版本 */
function recordSubtitle(record: CompareBatchRecord): string {
  const parts = [record.model_name]
  if (record.prompt_name) parts.push(record.prompt_name)
  if (record.prompt_version) parts.push(`Prompt ${record.prompt_version}`)
  return parts.join(' · ')
}
</script>

<template>
  <a-modal
    :visible="visible"
    @update:visible="(v: boolean) => emit('update:visible', v)"
    title="分析记录对比（按勾选记录）"
    :width="'min(1080px, calc(100vw - 24px))'"
    :footer="false"
    :modal-style="{ maxWidth: '1080px' }"
    :mask-closable="true"
  >
    <a-spin :loading="loading">
      <template v-if="data">
        <div v-if="data.thumbnail_path" style="text-align: center; margin-bottom: 16px">
          <img
            :src="getFileUrl(data.thumbnail_path)"
            alt="素材缩略图"
            style="max-height: 180px; border-radius: var(--radius-md)"
          />
        </div>

        <a-card title="基本信息" size="small" style="margin-bottom: 12px">
          <div class="compare-columns">
            <div
              v-for="(a, idx) in data.analyses"
              :key="'info-' + a.id"
              class="compare-column compare-info-card"
            >
              <div style="font-weight: 600; margin-bottom: 2px">记录 {{ idx + 1 }}</div>
              <div>{{ recordSubtitle(a) }}</div>
              <div style="color: var(--ink-3); white-space: nowrap">
                {{ formatDate(a.created_at) }}
              </div>
              <div style="margin-top: 4px">
                耗时
                <a-tag :color="a.processing_time_ms ? 'green' : 'gray'" size="small">
                  {{ formatMs(a.processing_time_ms) }}
                </a-tag>
                <a-tag :color="a.status === 'success' ? 'green' : 'red'" size="small">
                  {{ a.status === 'success' ? '成功' : '失败' }}
                </a-tag>
              </div>
              <div
                v-if="a.error"
                style="color: var(--seal); margin-top: 4px; word-break: break-all"
              >
                {{ a.error }}
              </div>
              <div v-if="a.prompt_text" class="prompt-block">
                <div class="prompt-title">
                  {{ a.prompt_name || '提示词' }}
                  <span v-if="a.prompt_version">Prompt {{ a.prompt_version }}</span>
                </div>
                <pre class="prompt-text">{{ a.prompt_text }}</pre>
              </div>
              <div v-else-if="a.prompt_version" class="prompt-missing">
                未找到{{ a.prompt_name ? `提示词「${a.prompt_name}」` : '提示词' }}（Prompt
                {{ a.prompt_version }}）的原文（可能提示词快照缺失或来自更早版本）
              </div>
            </div>
          </div>
        </a-card>

        <a-card title="标签差异（并排对比）" size="small" style="margin-bottom: 12px">
          <template #extra>
            <span v-if="tagDiffAvailable" style="font-size: 12px; color: var(--ink-3)">
              <a-tag color="arcoblue" size="small">共有标签</a-tag>
              <a-tag color="orangered" size="small">差异标签</a-tag>
            </span>
          </template>
          <div v-if="!tagDiffAvailable" class="tag-diff-unavailable">
            成功记录不足 2 条，无法计算差异
          </div>
          <div class="compare-columns">
            <div v-for="(a, idx) in data.analyses" :key="'tags-' + a.id" class="compare-column">
              <div class="record-col-title">记录 {{ idx + 1 }}（{{ a.tags.length }} 个标签）</div>
              <a-empty v-if="!a.tags.length" description="无标签" />
              <div v-else style="display: flex; flex-wrap: wrap; gap: 2px">
                <a-tooltip
                  v-for="t in a.tags"
                  :key="t.name"
                  :content="`类别: ${t.category} · 置信度: ${t.confidence}`"
                >
                  <a-tag
                    size="small"
                    :color="isDifferingTag(a, t.name) ? 'orangered' : 'arcoblue'"
                    style="margin: 1px"
                  >
                    {{ t.name }}
                  </a-tag>
                </a-tooltip>
              </div>
            </div>
          </div>
        </a-card>

        <a-card v-if="data.tag_diff" title="差异汇总" size="small">
          <div v-if="data.tag_diff.common.length" style="margin-bottom: 8px">
            <span style="color: var(--pine); font-weight: 600; font-size: 12px">
              = 共有 ({{ data.tag_diff.common.length }}):
            </span>
            <a-tag
              v-for="t in data.tag_diff.common"
              :key="'c-' + t"
              size="small"
              color="arcoblue"
              style="margin: 1px"
            >
              {{ t }}
            </a-tag>
          </div>
          <div v-if="data.tag_diff.differing.length">
            <span style="color: var(--amber); font-weight: 600; font-size: 12px">
              ≠ 差异 ({{ data.tag_diff.differing.length }}):
            </span>
            <span
              v-for="d in data.tag_diff.differing"
              :key="'d-' + d.name"
              style="margin: 1px; display: inline-flex; align-items: center; gap: 2px"
            >
              <a-tag size="small" color="orangered">{{ d.name }}</a-tag>
              <span style="font-size: 11px; color: var(--ink-3)"
                >记录 {{ differingWhere(d.name) }}</span
              >
            </span>
          </div>
          <a-empty
            v-if="!data.tag_diff.common.length && !data.tag_diff.differing.length"
            description="各记录之间没有可用标签（可能全部失败）"
          />
        </a-card>
      </template>
    </a-spin>
  </a-modal>
</template>

<style scoped>
.compare-columns {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}
.compare-column {
  flex: 1 1 220px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.compare-info-card {
  padding: 8px 10px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  font-size: 12px;
}
.tag-diff-unavailable {
  padding: 8px 10px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--ink-2);
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
}
.record-col-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
  margin-bottom: 6px;
}
.prompt-block {
  margin-top: 8px;
}
.prompt-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--ink-2);
}
.prompt-text {
  margin: 0;
  padding: 6px 8px;
  max-height: 160px;
  overflow: auto;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  color: var(--ink-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.prompt-missing {
  margin-top: 8px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--sheet);
  color: var(--ink-3);
  font-size: 11px;
}
</style>
