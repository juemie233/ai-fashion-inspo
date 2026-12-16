<script setup lang="ts">
/** 参数调优 → 「参数与采样」子页：编辑所选模型的参数覆盖（单请求原子保存）。
 *
 * 每个字段展示全局默认值与「覆盖」标记；与全局默认相等的值保存时由后端自动剔除覆盖。
 * 本组件直接调用 API 保存/清除，成功后 emit('saved') 由父容器刷新 config/overview。
 */

import { computed, reactive, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import {
  useAiSettingsApi,
  type AiConfigData,
  type AiConfigField,
  type AiConfigValues,
  type SaveConfigInput,
} from '@/composables/useAiSettingsApi'

const props = withDefaults(
  defineProps<{
    /** 当前编辑模型的配置（含 model/defaults/values/overrides/active_model）；null 显示空态 */
    config: AiConfigData | null
    /** 父级刷新中（与内部保存状态取或，用于禁用重复提交） */
    saving?: boolean
  }>(),
  { saving: false },
)

const emit = defineEmits<{
  /** 未保存修改项数变化（按字段计数） */
  (e: 'dirty-change', count: number): void
  /** 保存参数或清除覆盖成功，父级应刷新 config/overview */
  (e: 'saved'): void
}>()

const api = useAiSettingsApi()

/** 数值型字段元数据（范围/步长与原有设置面板保持一致） */
interface NumericFieldMeta {
  key: Exclude<AiConfigField, 'think'>
  label: string
  hint: string
  min: number
  max: number
  step: number
  control: 'slider' | 'number'
  width?: string
}

const NUMERIC_FIELDS: NumericFieldMeta[] = [
  {
    key: 'timeout',
    label: '分析超时（秒）',
    hint: 'timeout：单次分析请求超时秒数；超时不会自动重试，可配合更大的超时或减小图片。',
    min: 10,
    max: 300,
    step: 1,
    control: 'number',
    width: '120px',
  },
  {
    key: 'temperature',
    label: 'Temperature',
    hint: 'temperature：越高越发散、越低越稳定；与 top_p / top_k 共同控制采样多样性。',
    min: 0,
    max: 2,
    step: 0.05,
    control: 'slider',
  },
  {
    key: 'top_p',
    label: 'Top P',
    hint: 'top_p：核采样阈值，仅从累计概率达到该值的候选 token 中采样。',
    min: 0,
    max: 1,
    step: 0.05,
    control: 'slider',
  },
  {
    key: 'top_k',
    label: 'Top K',
    hint: 'top_k：每步只从概率最高的 K 个 token 中采样。',
    min: 1,
    max: 100,
    step: 1,
    control: 'number',
    width: '120px',
  },
  {
    key: 'num_predict',
    label: 'Max Tokens',
    hint: 'num_predict：最大输出 token 数；思考模式下会自动放大到至少 8192，输出被截断时再自动加倍重试（封顶 8192）。',
    min: 64,
    max: 8192,
    step: 64,
    control: 'number',
    width: '140px',
  },
  {
    key: 'num_ctx',
    label: '上下文窗口',
    hint: 'num_ctx：视觉模型编码图片消耗大量 token，过小会截断输出（建议 ≥ 8192）；遇上下文窗口错误或输出截断会自动加倍重试（封顶 65536）。',
    min: 1024,
    max: 131072,
    step: 1024,
    control: 'number',
    width: '160px',
  },
]

const ALL_FIELDS: AiConfigField[] = [
  'timeout',
  'temperature',
  'top_p',
  'top_k',
  'num_predict',
  'num_ctx',
  'think',
]

const FIELD_LABELS: Record<AiConfigField, string> = {
  timeout: '分析超时',
  temperature: 'Temperature',
  top_p: 'Top P',
  top_k: 'Top K',
  num_predict: 'Max Tokens',
  num_ctx: '上下文窗口',
  think: '思考模式',
}

function emptyValues(): AiConfigValues {
  return {
    timeout: 0,
    temperature: 0,
    top_p: 0,
    top_k: 0,
    num_predict: 0,
    num_ctx: 0,
    think: false,
  }
}

/** 内部表单与「上次保存值」基线：dirty 按二者差异计算 */
const form = reactive<AiConfigValues>(emptyValues())
const baseline = ref<AiConfigValues>(emptyValues())
const savingLocal = ref(false)

const busy = computed(() => savingLocal.value || props.saving)
const defaults = computed<AiConfigValues>(() => props.config?.defaults ?? emptyValues())
const dirtyCount = computed(
  () => ALL_FIELDS.filter((key) => form[key] !== baseline.value[key]).length,
)
/** 当前模型是否在 model_configs.json 中还有覆盖键（含遗留等于默认值的键，便于清除） */
const hasOverrides = computed(() => Object.keys(props.config?.overrides ?? {}).length > 0)
/** 是否存在「等于全局默认值」的遗留覆盖键：不显示为覆盖，保存或清除后由后端清理 */
const hasLegacyOverrides = computed(() => {
  const cfg = props.config
  if (!cfg) return false
  return ALL_FIELDS.some(
    (key) => cfg.overrides[key] !== undefined && cfg.overrides[key] === cfg.defaults[key],
  )
})

/** 用最新 config 重置表单与基线（模型切换/父级刷新后调用） */
function applyConfig(cfg: AiConfigData | null) {
  if (!cfg) {
    const empty = emptyValues()
    Object.assign(form, empty)
    baseline.value = empty
    return
  }
  const values: AiConfigValues = { ...cfg.defaults, ...cfg.values }
  Object.assign(form, values)
  baseline.value = { ...values }
}

watch(() => props.config, applyConfig, { immediate: true })
watch(dirtyCount, (count) => emit('dirty-change', count))

/** 当前表单值是否偏离全局默认（决定「覆盖」标记与行内「恢复默认」） */
function isOverridden(key: AiConfigField): boolean {
  return form[key] !== defaults.value[key]
}

/** 全局默认展示文案（超时带单位，think 转中文） */
function defaultValueText(key: AiConfigField): string {
  const value = defaults.value[key]
  if (key === 'think') return value ? '开启' : '关闭'
  return key === 'timeout' ? `${value} 秒` : String(value)
}

/** 行内恢复某项为全局默认（需再点保存才写入；与默认相等时后端会自动剔除覆盖） */
function restoreFieldDefault(key: AiConfigField) {
  if (busy.value || !props.config) return
  Object.assign(form, { [key]: defaults.value[key] })
  Message.info(`已将「${FIELD_LABELS[key]}」恢复为全局默认值，点击「保存参数」后生效`)
}

/** 撤销未保存修改：回到上次保存（或刚加载）的值 */
function resetChanges() {
  if (dirtyCount.value === 0 || busy.value) return
  Object.assign(form, baseline.value)
  Message.info('已撤销未保存的修改')
}

/** 保存参数：单次 PUT /ai/config 提交当前全部 7 项，后端自动剔除等于默认值的覆盖 */
async function handleSave() {
  if (!props.config || busy.value) return
  if (dirtyCount.value === 0) {
    Message.info('没有需要保存的修改')
    return
  }
  const model = props.config.model
  savingLocal.value = true
  try {
    const payload: SaveConfigInput = {
      model,
      timeout: form.timeout,
      temperature: form.temperature,
      top_p: form.top_p,
      top_k: form.top_k,
      num_predict: form.num_predict,
      num_ctx: form.num_ctx,
      think: form.think,
    }
    const data = await api.saveConfig(payload)
    const nextValues: AiConfigValues = data.values ?? { ...form }
    Object.assign(form, nextValues)
    baseline.value = { ...nextValues }
    Message.success(`参数已保存（模型 ${data.model || model}），将在下一次 AI 分析任务中生效`)
    emit('saved')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '保存参数失败'))
  } finally {
    savingLocal.value = false
  }
}

/** 清除本模型全部参数覆盖：确认后 DELETE /ai/model-config?model=，不影响 Prompt */
function handleClearOverrides() {
  if (!props.config || busy.value || !hasOverrides.value) return
  const model = props.config.model
  Modal.confirm({
    title: '清除本模型参数覆盖',
    content: `将删除模型「${model}」在 model_configs.json 中的全部参数覆盖，回退到全局默认值；该模型的 Prompt 不受影响。当前未保存的参数修改也会被丢弃，确定继续？`,
    okText: '确认清除',
    cancelText: '取消',
    onOk: () => doClearOverrides(model),
  })
}

async function doClearOverrides(model: string) {
  savingLocal.value = true
  try {
    const data = await api.clearModelConfig(model)
    const nextValues: AiConfigValues = data.values ?? { ...defaults.value }
    Object.assign(form, nextValues)
    baseline.value = { ...nextValues }
    Message.success(data.message || '已清除参数覆盖，恢复全局默认值')
    emit('saved')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '清除参数覆盖失败'))
  } finally {
    savingLocal.value = false
  }
}
</script>

<template>
  <a-card title="参数与采样" size="small">
    <template #extra>
      <span v-if="config" class="muted">编辑模型：{{ config.model }}</span>
    </template>

    <a-empty v-if="!config" description="暂无可编辑的模型配置，请先选择可用模型" />
    <template v-else>
      <p class="hint-text">
        参数作用域为「全局默认（只读）+ 当前模型覆盖」。全局默认来自
        <code>.env</code> / 代码默认；保存后将在<strong>下一次 AI 分析任务</strong
        >中生效，已排队/运行中的任务仍使用提交时的配置。
      </p>
      <p v-if="hasLegacyOverrides" class="hint-text legacy-note">
        检测到该模型存在与全局默认值相等的遗留覆盖键（不显示为「覆盖」）；保存参数或清除覆盖后会自动清理。
      </p>

      <a-form :model="form" label-align="left" :label-col-style="{ width: '120px' }">
        <a-form-item v-for="f in NUMERIC_FIELDS" :key="f.key" :label="f.label">
          <div class="param-control" :data-field="f.key">
            <div class="param-input-row">
              <a-slider
                v-if="f.control === 'slider'"
                v-model="form[f.key]"
                :min="f.min"
                :max="f.max"
                :step="f.step"
                :format-tooltip="(v: number) => v.toFixed(2)"
                style="max-width: 280px"
              />
              <a-input-number
                v-else
                v-model="form[f.key]"
                :min="f.min"
                :max="f.max"
                :step="f.step"
                :style="{ width: f.width || '140px' }"
              />
              <span v-if="f.control === 'slider'" class="value-text">
                {{ Number(form[f.key]).toFixed(2) }}
              </span>
              <span class="default-text">全局默认：{{ defaultValueText(f.key) }}</span>
              <a-tag v-if="isOverridden(f.key)" color="orange" size="small">覆盖</a-tag>
              <a-button
                v-if="isOverridden(f.key)"
                size="mini"
                :disabled="busy"
                @click="restoreFieldDefault(f.key)"
                >恢复默认</a-button
              >
            </div>
            <div class="field-hint">{{ f.hint }}</div>
          </div>
        </a-form-item>

        <a-form-item label="思考模式">
          <div class="param-control" data-field="think">
            <div class="param-input-row">
              <a-switch v-model="form.think" />
              <span class="default-text">全局默认：{{ defaultValueText('think') }}</span>
              <a-tag v-if="isOverridden('think')" color="orange" size="small">覆盖</a-tag>
              <a-button
                v-if="isOverridden('think')"
                size="mini"
                :disabled="busy"
                @click="restoreFieldDefault('think')"
                >恢复默认</a-button
              >
            </div>
            <div class="field-hint">
              think：仅思考型模型生效；开启后更慢、token
              消耗更大，可能提升推理质量；思考模式返回空内容时会自动回退非思考模式重试。
            </div>
          </div>
        </a-form-item>
      </a-form>

      <a-divider style="margin: 12px 0" />

      <div class="action-bar">
        <a-space wrap>
          <a-button
            type="primary"
            :loading="busy"
            :disabled="dirtyCount === 0 || busy"
            @click="handleSave"
            >保存参数</a-button
          >
          <a-button :disabled="dirtyCount === 0 || busy" @click="resetChanges">撤销修改</a-button>
          <a-button
            status="danger"
            :loading="busy"
            :disabled="!hasOverrides || busy"
            @click="handleClearOverrides"
            >清除本模型参数覆盖</a-button
          >
        </a-space>
        <span class="dirty-hint">
          {{ dirtyCount > 0 ? `未保存 ${dirtyCount} 项修改` : '当前无未保存修改' }}
        </span>
      </div>

      <p class="hint-text" style="margin-top: 10px; margin-bottom: 0">
        保存只写入当前模型的覆盖：与全局默认相等的字段会自动取消覆盖，模型无任何覆盖时从
        model_configs.json
        删除该模型条目；「清除本模型参数覆盖」直接删除该模型的全部参数覆盖（不影响
        Prompt），立即回退到全局默认值。
      </p>
    </template>
  </a-card>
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
  margin: 0 0 12px;
}
.legacy-note {
  color: var(--amber);
}
.param-control {
  width: 100%;
}
.param-input-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.default-text {
  font-size: 12px;
  color: var(--ink-3);
  white-space: nowrap;
}
.value-text {
  font-size: 13px;
  color: var(--ink-2);
  min-width: 36px;
}
.field-hint {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.6;
  margin-top: 4px;
}
.action-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.dirty-hint {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
