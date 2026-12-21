<script setup lang="ts">
/** 参数调优 → 「模型配置」子页：只读全局默认、全部可用模型总览、行内清除与跨模型复制。
 *
 * 本页不切换激活模型；「编辑」只通知父容器选中该模型并切到参数页。
 * 清除参数/Prompt 覆盖与复制均先确认，成功后 emit('changed') 由父容器刷新 overview
 * 以及受影响模型的 config/prompt。
 */

import { computed, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import {
  useAiSettingsApi,
  type AiConfigField,
  type AiConfigValues,
  type ModelConfigChangePayload,
  type ModelConfigCopyResult,
  type ModelConfigOverview,
  type ModelConfigOverviewItem,
} from '@/composables/useAiSettingsApi'

const props = withDefaults(
  defineProps<{
    /** 模型配置总览（全局默认 + 全部可用模型）；null 显示空态 */
    overview: ModelConfigOverview | null
    /** 父级刷新中（表格 loading） */
    loading?: boolean
    /** 当前参数/Prompt 页有未保存修改：操作确认中补充“未保存修改将丢失”提示 */
    hasUnsaved?: boolean
  }>(),
  { loading: false, hasUnsaved: false },
)

const emit = defineEmits<{
  /** 点击行内「编辑」：父容器选中该模型并切到参数页 */
  (e: 'edit', model: string): void
  /** 清除参数/Prompt 覆盖或复制成功：父容器刷新 overview 与受影响模型数据 */
  (e: 'changed', payload: ModelConfigChangePayload): void
}>()

const api = useAiSettingsApi()

/** 全局默认展示字段（顺序与后端 CONFIG_FIELDS 一致） */
interface DefaultFieldMeta {
  key: AiConfigField
  label: string
  unit?: string
}

const DEFAULT_FIELDS: DefaultFieldMeta[] = [
  { key: 'timeout', label: '分析超时（timeout）', unit: ' 秒' },
  { key: 'temperature', label: 'Temperature' },
  { key: 'top_p', label: 'Top P' },
  { key: 'top_k', label: 'Top K' },
  { key: 'num_predict', label: 'Max Tokens（num_predict）' },
  { key: 'num_ctx', label: '上下文窗口（num_ctx）' },
  { key: 'think', label: '思考模式（think）' },
]

const models = computed(() => props.overview?.models ?? [])
const defaults = computed<AiConfigValues | null>(() => props.overview?.defaults ?? null)

/** 全局默认值文案：think 转开启/关闭，timeout 带秒 */
function formatDefaultValue(field: DefaultFieldMeta): string {
  const value = defaults.value?.[field.key]
  if (value === undefined) return '—'
  if (field.key === 'think') return value ? '开启' : '关闭'
  return `${value}${field.unit ?? ''}`
}

/** 参数覆盖 tag 文案：优先展示「字段=值」，未知字段仅展示字段名 */
function formatOverrideText(record: ModelConfigOverviewItem, field: string): string {
  const raw = record.overrides as Record<string, unknown> | undefined
  const value = raw?.[field]
  if (value === undefined || value === null) return field
  if (typeof value === 'boolean') return `${field}=${value ? '开启' : '关闭'}`
  return `${field}=${value}`
}

/**
 * 有效参数覆盖字段：旧 model_configs.json 可能带「值等于全局默认」的遗留键，
 * 它们不产生实际覆盖，不在总览里显示为覆盖（保存一次即由后端清理）。
 */
function effectiveConfigFields(record: ModelConfigOverviewItem): string[] {
  const defaults = props.overview?.defaults
  if (!defaults) return record.config_fields ?? []
  const raw = record.overrides as Record<string, unknown> | undefined
  return (record.config_fields ?? []).filter((field) => {
    if (!(field in defaults)) return true
    return raw?.[field] !== defaults[field as AiConfigField]
  })
}

/** 下拉选项：标注当前生效与未安装，便于用户识别离线模型 */
function optionFor(model: ModelConfigOverviewItem) {
  const suffix = `${model.is_active ? '（当前生效）' : ''}${model.installed ? '' : '（未安装）'}`
  return { label: `${model.name}${suffix}`, value: model.name }
}

const sourceOptions = computed(() => models.value.map((m) => optionFor(m)))

/** 有未保存草稿时追加到清除/复制确认文案（操作可能覆盖当前编辑模型的草稿） */
function unsavedWarning(): string {
  return props.hasUnsaved
    ? '当前有未保存的参数/Prompt 修改；若操作涉及正在编辑的模型，这些未保存修改将丢失。'
    : ''
}

// ===== 行内清除覆盖 =====

const busyKey = ref('')

function handleEdit(record: ModelConfigOverviewItem) {
  if (busyKey.value) return
  emit('edit', record.name)
}

/** 清除参数覆盖：确认后 DELETE /ai/model-config?model=（不影响 Prompt） */
function confirmClearConfig(record: ModelConfigOverviewItem) {
  if (!record.has_config || busyKey.value) return
  Modal.confirm({
    title: '清除参数覆盖',
    content: `将删除模型「${record.name}」的全部参数覆盖，回退到全局默认值；不影响该模型的 Prompt。${unsavedWarning()}确定继续？`,
    okText: '确认清除',
    cancelText: '取消',
    onOk: () => clearConfig(record.name),
  })
}

async function clearConfig(name: string) {
  if (busyKey.value) return
  busyKey.value = `config:${name}`
  try {
    const data = await api.clearModelConfig(name)
    Message.success(data.message || '已清除参数覆盖，恢复全局默认值')
    emit('changed', { model: name, kind: 'config' })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '清除参数覆盖失败'))
  } finally {
    busyKey.value = ''
  }
}

/** 解除提示词绑定：确认后 DELETE /ai/prompt?model=，回退系统默认 Prompt */
function confirmClearPrompt(record: ModelConfigOverviewItem) {
  if (!record.has_prompt || busyKey.value) return
  Modal.confirm({
    title: '解除提示词绑定',
    content: `将解除模型「${record.name}」当前绑定的命名提示词，回退到只读系统默认 Prompt；提示词库模板不会被删除。${unsavedWarning()}确定继续？`,
    okText: '确认清除',
    cancelText: '取消',
    onOk: () => clearPrompt(record.name),
  })
}

async function clearPrompt(name: string) {
  if (busyKey.value) return
  busyKey.value = `prompt:${name}`
  try {
    const data = await api.resetPrompt(name)
    Message.success(data.message || '已恢复系统默认提示词')
    emit('changed', { model: name, kind: 'prompt' })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '解除提示词绑定失败'))
  } finally {
    busyKey.value = ''
  }
}

// ===== 跨模型复制 =====

const copySource = ref('')
const copyDestination = ref('')
const copyLoading = ref(false)

const destinationOptions = computed(() =>
  models.value.filter((m) => m.name !== copySource.value).map((m) => optionFor(m)),
)
const sourceModel = computed(() => models.value.find((m) => m.name === copySource.value) ?? null)
/** 源模型至少要有参数或 Prompt 覆盖，否则后端 400；前端提前提示并禁用按钮 */
const sourceHasContent = computed(() => {
  const model = sourceModel.value
  return !!model && (model.has_config || model.has_prompt)
})
const canCopy = computed(
  () =>
    !!copySource.value &&
    !!copyDestination.value &&
    copySource.value !== copyDestination.value &&
    sourceHasContent.value &&
    !copyLoading.value &&
    !busyKey.value,
)

function handleSourceChange(value: unknown) {
  const next = typeof value === 'string' ? value : ''
  copySource.value = next
  // 目标不含源：新源与当前目标相同或目标已不在可选列表时清空目标
  if (
    copyDestination.value &&
    (copyDestination.value === next || !models.value.some((m) => m.name === copyDestination.value))
  ) {
    copyDestination.value = ''
  }
}

function handleDestinationChange(value: unknown) {
  copyDestination.value = typeof value === 'string' ? value : ''
}

/** 复制结果提示：把 copied_config / copied_prompt 两个布尔值翻译成可读文案 */
function formatCopyResult(data: ModelConfigCopyResult): string {
  const configText = data.copied_config ? '参数覆盖：已复制' : '参数覆盖：无（未复制）'
  const promptText = data.copied_prompt ? 'Prompt：已共享同一模板' : 'Prompt：无（未复制）'
  return `${configText}；${promptText}`
}

function confirmCopy() {
  if (!canCopy.value) return
  const source = copySource.value
  const destination = copyDestination.value
  Modal.confirm({
    title: '确认复制模型配置',
    content: `将把源模型「${source}」的参数覆盖复制到目标「${destination}」（整份替换目标现有参数覆盖）；若源模型绑定了命名提示词，目标将共享绑定同一提示词模板（不是独立副本，之后修改该模板会同时影响源/目标模型；源未绑定时不改目标 Prompt）。${unsavedWarning()}确定继续？`,
    okText: '确认复制',
    cancelText: '取消',
    onOk: () => doCopy(source, destination),
  })
}

async function doCopy(source: string, destination: string) {
  copyLoading.value = true
  try {
    const data = await api.copyModelConfig(source, destination)
    const from = data.source || source
    const to = data.destination || destination
    Message.success(`复制完成（${from} → ${to}）：${formatCopyResult(data)}`)
    emit('changed', { model: to, kind: 'copy' })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '复制模型配置失败'))
  } finally {
    copyLoading.value = false
  }
}
</script>

<template>
  <a-space direction="vertical" :size="16" style="max-width: none; width: 100%">
    <!-- 只读全局默认 -->
    <a-card title="全局默认（只读）" size="small">
      <template #extra>
        <span class="muted">来自 .env / 代码默认</span>
      </template>
      <template v-if="overview">
        <p class="hint-text">
          以下为全局默认值（来自 <code>.env</code> / 代码默认），第一批只读；需要修改全局默认请改
          <code>.env</code> 后重启后端。模型未覆盖的字段即继承这些值。
        </p>
        <div class="defaults-grid">
          <div v-for="f in DEFAULT_FIELDS" :key="f.key" class="defaults-item" :data-default="f.key">
            <span class="defaults-label">{{ f.label }}</span>
            <span class="defaults-value">{{ formatDefaultValue(f) }}</span>
          </div>
        </div>
        <a-alert v-if="!overview.ollama_connected" type="warning" style="margin-top: 12px">
          Ollama
          当前未连接：已安装状态可能不准确（全部标注为「未安装」）；已有配置与当前生效模型仍可编辑，保存后待模型可用时生效。
        </a-alert>
      </template>
      <a-empty v-else description="暂无全局默认数据" />
    </a-card>

    <!-- 模型总览 -->
    <a-card title="模型配置总览" size="small">
      <template #extra>
        <span class="muted">共 {{ models.length }} 个可用模型</span>
      </template>
      <p class="hint-text">
        列出全部可用模型（已安装 Ollama
        模型、已配置模型与当前生效模型）；「清除」只删除对应覆盖项并回退到全局默认，操作前会确认。
      </p>
      <a-alert v-if="hasUnsaved" type="warning" style="margin-bottom: 10px">
        当前有未保存的参数或 Prompt
        修改：清除/复制若涉及正在编辑的模型，未保存草稿会被丢弃；建议先到对应子页保存或撤销。
      </a-alert>
      <a-table
        v-if="models.length"
        :data="models"
        :loading="loading"
        :pagination="false"
        :bordered="false"
        size="small"
        row-key="name"
        :scroll="{ x: 920 }"
      >
        <template #columns>
          <a-table-column title="模型" :width="220">
            <template #cell="{ record }">
              <div class="model-cell">
                <span class="model-name">{{ record.name }}</span>
                <a-tag v-if="record.is_active" color="green" size="small">当前生效</a-tag>
                <a-tag v-if="!record.installed" color="orange" size="small">未安装</a-tag>
              </div>
            </template>
          </a-table-column>
          <a-table-column title="参数覆盖" :width="250">
            <template #cell="{ record }">
              <div v-if="record.has_config && record.config_fields?.length" class="tag-wrap">
                <template v-if="effectiveConfigFields(record).length">
                  <a-tag
                    v-for="field in effectiveConfigFields(record)"
                    :key="field"
                    color="arcoblue"
                    size="small"
                    >{{ formatOverrideText(record, field) }}</a-tag
                  >
                </template>
                <span v-else class="muted">继承默认（含遗留键）</span>
              </div>
              <span v-else class="muted">继承默认</span>
            </template>
          </a-table-column>
          <a-table-column title="Prompt" :width="180">
            <template #cell="{ record }">
              <template v-if="record.has_prompt">
                <a-tag color="arcoblue" size="small">自定义</a-tag>
                <span class="muted">{{ record.prompt_length }} 字符</span>
              </template>
              <span v-else class="muted">继承默认</span>
            </template>
          </a-table-column>
          <a-table-column title="操作" :width="300">
            <template #cell="{ record }">
              <a-space wrap :size="4">
                <a-button size="mini" :disabled="!!busyKey" @click="handleEdit(record)"
                  >编辑</a-button
                >
                <a-button
                  size="mini"
                  :loading="busyKey === `config:${record.name}`"
                  :disabled="!record.has_config || !!busyKey"
                  @click="confirmClearConfig(record)"
                  >清除参数覆盖</a-button
                >
                <a-button
                  size="mini"
                  :loading="busyKey === `prompt:${record.name}`"
                  :disabled="!record.has_prompt || !!busyKey"
                  @click="confirmClearPrompt(record)"
                  >解除提示词绑定</a-button
                >
              </a-space>
            </template>
          </a-table-column>
        </template>
      </a-table>
      <a-empty v-else description="暂无可用模型，请先到「模型管理」安装模型或检查 Ollama 连接" />
    </a-card>

    <!-- 跨模型复制 -->
    <a-card title="跨模型复制" size="small">
      <p class="hint-text">
        把源模型的参数覆盖复制到目标模型（整份替换目标现有参数覆盖）；若源模型绑定了命名提示词，
        目标将共享绑定同一提示词模板（不是独立副本，修改该模板会同时影响两个模型；源未绑定时不改目标
        Prompt）；源没有任何覆盖时无法复制。目标仅可从可用模型下拉选择，未安装模型会标注。
      </p>
      <div class="copy-row">
        <div class="copy-field">
          <span class="copy-label">源模型</span>
          <a-select
            :model-value="copySource || undefined"
            :options="sourceOptions"
            placeholder="选择源模型"
            allow-search
            :disabled="!models.length || !!busyKey"
            style="width: 240px; max-width: 100%"
            @change="handleSourceChange"
          />
        </div>
        <span class="copy-arrow">→</span>
        <div class="copy-field">
          <span class="copy-label">目标模型</span>
          <a-select
            :model-value="copyDestination || undefined"
            :options="destinationOptions"
            placeholder="选择目标模型（不含源）"
            allow-search
            :disabled="!copySource || !!busyKey"
            style="width: 240px; max-width: 100%"
            @change="handleDestinationChange"
          />
        </div>
        <a-button type="primary" :loading="copyLoading" :disabled="!canCopy" @click="confirmCopy"
          >复制配置</a-button
        >
      </div>
      <a-alert v-if="copySource && !sourceHasContent" type="warning" style="margin-top: 10px">
        源模型「{{ copySource }}」没有参数或 Prompt 覆盖，无法复制；请先为它保存参数或
        Prompt，或选择其他源模型。
      </a-alert>
      <p v-if="!copySource" class="hint-text" style="margin: 10px 0 0">
        请先选择源模型，再选择目标模型；复制前会再确认一次覆盖目标现有配置。
      </p>
    </a-card>
  </a-space>
</template>

<style scoped>
.muted {
  font-size: 12px;
  color: var(--ink-3);
}
.hint-text {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.7;
  margin: 0 0 10px;
}
.defaults-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 8px 12px;
}
.defaults-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  font-size: 12px;
}
.defaults-label {
  color: var(--ink-2);
}
.defaults-value {
  color: var(--ink);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.model-cell {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.model-name {
  font-weight: 500;
  color: var(--ink);
  word-break: break-all;
}
.tag-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.copy-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 12px;
}
.copy-field {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.copy-label {
  font-size: 12px;
  color: var(--ink-2);
  white-space: nowrap;
}
.copy-arrow {
  color: var(--ink-3);
}
@media (max-width: 767px) {
  .copy-row {
    align-items: stretch;
  }
  .copy-field {
    width: 100%;
  }
  .copy-field :deep(.arco-select) {
    flex: 1;
    min-width: 0;
  }
  .copy-arrow {
    display: none;
  }
}
</style>
