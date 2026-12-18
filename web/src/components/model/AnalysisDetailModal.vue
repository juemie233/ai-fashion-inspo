<script setup lang="ts">
/** 分析详情弹窗：模型信息、提取标签与 AI 原始响应。 */

import { computed } from 'vue'
import { formatMs, formatDate } from '@/utils/format'
import type { AnalysisDetail } from '@/types/analysis'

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

/** 详情标签分类顺序（含历史 PascalCase 与穿搭大标签） */
const tagCategories = [
  'style',
  'item_type',
  'color',
  'fit',
  'design_detail',
  'material',
  'item_feature',
  'body_part',
  'attribute',
  'outfit',
  'atmosphere',
  'expression',
  'leg_posture',
  'Atmosphere',
  'Expression',
  'Leg_Posture',
]

/** 标签分类中文名（snake_case 新体系；旧 PascalCase 类别保留兜底历史快照） */
const tagCategoryLabel: Record<string, string> = {
  style: '风格',
  item_type: '单品类型',
  color: '颜色',
  design_detail: '款式细节',
  material: '面料',
  item_feature: '单品特征',
  fit: '版型',
  body_part: '身体部位/穿着方式',
  attribute: '属性',
  outfit: '穿搭大标签',
  atmosphere: '氛围',
  expression: '表情',
  leg_posture: '腿部姿态',
  Atmosphere: '氛围',
  Expression: '表情',
  Leg_Posture: '腿部姿态',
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

        <div v-if="displayTags.length > 0">
          <h4 style="margin-bottom: 8px">提取的标签</h4>
          <a-space
            v-for="cat in tagCategories"
            :key="cat"
            style="margin-bottom: 8px"
            align="center"
            wrap
          >
            <a-tag color="arcoblue" size="small">{{ tagCategoryLabel[cat] || cat }}</a-tag>
            <template v-for="tag in displayTags.filter((t) => t.category === cat)" :key="tag.name">
              <a-tag size="small" style="border-radius: 999px">
                {{ tag.name }}
                <span style="font-size: 11px; color: var(--ink-3); margin-left: 2px">{{
                  tag.confidence
                }}</span>
              </a-tag>
            </template>
            <span
              v-if="!displayTags.some((t) => t.category === cat)"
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
