<script setup lang="ts">
/** 批量高级编辑抽屉：规则构建（多规则按序）→ dry-run 预览 → 确认执行。 */

import { computed, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { batchEditTags } from '@/api/tagAdvanced'
import { useTagEvents } from '@/composables/useTagEvents'
import TagRuleForm from './TagRuleForm.vue'
import type { BatchEditPreviewItem, BatchEditResult, BatchEditRule } from '@/types/tagAdvanced'

const visible = defineModel<boolean>('visible', { required: true })
const { notifyTagChanged } = useTagEvents()

const props = defineProps<{
  initialTagIds?: number[]
  initialCategory?: string
}>()

// ── 规则列表 ──
const rules = ref<BatchEditRule[]>([])

function emptyRule(): BatchEditRule {
  return { type: 'regex_replace', pattern: '', replacement: '', scope: {} }
}

function addRule() {
  invalidatePreview()
  rules.value.push(emptyRule())
}

function removeRule(index: number) {
  invalidatePreview()
  rules.value.splice(index, 1)
}

function onRuleChange(index: number, rule: BatchEditRule) {
  invalidatePreview()
  rules.value[index] = rule
}

/** 规则/范围变化后旧预览立即作废，防止确认框显示旧数量而执行新规则 */
function invalidatePreview() {
  preview.value = []
  previewResult.value = null
}

/** 选择“指定标签/类别/来源/关键词”但尚未填值：禁止拿旧预览或空范围执行 */
function hasIncompleteScope(rule: BatchEditRule): boolean {
  const scope = rule.scope
  if (!scope) return false
  const keys = Object.keys(scope)
  if (keys.length === 0) return false
  if ('tag_ids' in scope) return !scope.tag_ids?.length
  if ('category' in scope) return !String(scope.category ?? '').trim()
  if ('source' in scope) return !String(scope.source ?? '').trim()
  if ('search' in scope) return !String(scope.search ?? '').trim()
  return false
}

function checkRulesReady(): boolean {
  if (!rules.value.length) {
    Message.warning('请先添加规则')
    return false
  }
  if (rules.value.some(hasIncompleteScope)) {
    Message.warning('请补全每条规则的作用范围，或选择「全部标签」后再操作')
    return false
  }
  return true
}

// ── 打开时按初始范围预填首条规则 ──
watch(visible, (v) => {
  if (!v) {
    preview.value = []
    previewResult.value = null
    // 关闭时清空已配置的规则，下次打开从干净状态重新开始
    rules.value = []
    return
  }
  if (rules.value.length === 0) {
    const first = emptyRule()
    if (props.initialTagIds?.length) {
      first.scope = { tag_ids: props.initialTagIds }
    } else if (props.initialCategory) {
      first.scope = { category: props.initialCategory }
    }
    rules.value = [first]
  }
})

// ── 预览 / 执行 ──
const preview = ref<BatchEditPreviewItem[]>([])
const previewResult = ref<BatchEditResult | null>(null)
const previewing = ref(false)
const executing = ref(false)

const ACTION_LABELS: Record<string, string> = { rename: '改名', merge: '合并', skip: '跳过' }

async function runPreview() {
  if (!checkRulesReady()) return
  previewing.value = true
  try {
    const data = await batchEditTags({ dry_run: true, rules: rules.value })
    preview.value = data.preview ?? []
    previewResult.value = data
    if (!preview.value.length) {
      Message.info('没有标签会发生变化')
    }
  } catch (e) {
    Message.error(getApiErrorMessage(e, '预览失败'))
  } finally {
    previewing.value = false
  }
}

function confirmExecute() {
  if (!previewResult.value || !preview.value.length) {
    Message.warning('请先预览确认影响范围')
    return
  }
  if (!checkRulesReady()) return
  const s = previewResult.value.summary
  Modal.confirm({
    title: '确认执行',
    content: `将执行：改名 ${s.renamed} 个、合并 ${s.merged} 个、跳过 ${s.skipped} 个。确定继续吗？`,
    okText: '执行',
    onOk: async () => {
      executing.value = true
      try {
        const data = await batchEditTags({ dry_run: false, rules: rules.value })
        const sum = data.summary
        if (data.errors?.length) {
          // 部分失败不回滚：改名/合并是分步提交的，失败项已跳过，成功项保留
          Message.warning(
            `执行完成：改名 ${sum.renamed} 个、合并 ${sum.merged} 个，${data.errors.length} 处失败（已跳过，成功项不回滚）` +
              `：${data.errors.map((e) => e.message).join('；')}`,
          )
        } else {
          Message.success(
            `执行完成：改名 ${sum.renamed} 个、合并 ${sum.merged} 个` +
              (data.batch_id ? `（批次 ${data.batch_id}）` : ''),
          )
        }
        notifyTagChanged({
          type: 'batch-edited',
          tagIds: preview.value.map((item) => item.tag_id),
        })
        preview.value = []
        previewResult.value = null
        rules.value = []
        visible.value = false
      } catch (e) {
        Message.error(getApiErrorMessage(e, '执行失败'))
      } finally {
        executing.value = false
      }
    },
  })
}

const summaryText = computed(() => {
  const s = previewResult.value?.summary
  if (!s) return ''
  return `改名 ${s.renamed} · 合并 ${s.merged} · 跳过 ${s.skipped}`
})

const previewTitle = computed(() => {
  const total = previewResult.value?.preview_total ?? preview.value.length
  return total > preview.value.length
    ? `影响预览（前 ${preview.value.length} / 共 ${total} 条）`
    : `影响预览（${preview.value.length} 条）`
})
</script>

<template>
  <a-drawer v-model:visible="visible" title="批量高级编辑" :width="720" :footer="false">
    <div class="be-drawer">
      <!-- 规则列表 -->
      <div class="rules-area">
        <TagRuleForm
          v-for="(rule, i) in rules"
          :key="i"
          :rule="rule"
          :index="i"
          @change="(r: BatchEditRule) => onRuleChange(i, r)"
          @remove="removeRule(i)"
        />
        <a-button type="outline" long @click="addRule">+ 添加规则</a-button>
      </div>

      <!-- 预览结果 -->
      <div v-if="preview.length || previewing" class="preview-area">
        <div class="preview-head">
          <span>{{ previewTitle }}</span>
          <span v-if="summaryText" class="summary-text">{{ summaryText }}</span>
        </div>
        <a-spin :loading="previewing">
          <a-table :data="preview" :pagination="false" size="small" :scroll="{ y: 240 }">
            <template #columns>
              <a-table-column title="原名称" data-index="from" />
              <a-table-column title="变化" :width="140">
                <template #cell="{ record }">
                  <template v-if="record.action === 'merge'">
                    → 合并到「{{ record.target?.name ?? record.to }}」
                  </template>
                  <template v-else-if="record.action === 'rename'">→ {{ record.to }}</template>
                  <template v-else>—</template>
                </template>
              </a-table-column>
              <a-table-column title="动作" :width="80">
                <template #cell="{ record }">{{ ACTION_LABELS[record.action] }}</template>
              </a-table-column>
              <a-table-column title="冲突" :width="80">
                <template #cell="{ record }">
                  <a-tag v-if="record.conflict" color="orange">目标已存在</a-tag>
                  <span v-else>—</span>
                </template>
              </a-table-column>
            </template>
          </a-table>
        </a-spin>
      </div>

      <!-- 底部操作 -->
      <div class="be-footer">
        <a-space>
          <a-button type="primary" :loading="previewing" @click="runPreview">预览</a-button>
          <a-button type="primary" status="danger" :loading="executing" @click="confirmExecute">
            执行
          </a-button>
        </a-space>
        <span class="footer-hint">规则按顺序逐条作用于标签；新名已存在时自动合并到该标签</span>
      </div>
    </div>
  </a-drawer>
</template>

<style scoped>
.be-drawer {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.rules-area {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.preview-area {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 10px 12px;
}
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
}
.summary-text {
  font-weight: normal;
  color: var(--ink-3);
  font-size: 12px;
}
.be-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.footer-hint {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
