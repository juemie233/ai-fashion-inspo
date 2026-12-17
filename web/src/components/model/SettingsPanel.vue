<script setup lang="ts">
/** 分析配置与调优工作台（参数调优重构第一批）：作用域条 + 四个子页的容器。
 *
 * 作用域条选择任意可用模型编辑（不切激活模型）；子页上报 dirty，切模型与离开路由前确认；
 * 保存/恢复/清除后由本容器刷新对应数据，试跑不影响任何配置。
 */

import { computed, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import {
  useAiSettingsApi,
  type AiConfigData,
  type ModelConfigChangePayload,
  type ModelConfigOverview,
  type ModelConfigOverviewItem,
  type PromptData,
} from '@/composables/useAiSettingsApi'
import SettingsParamsTab from '@/components/model/SettingsParamsTab.vue'
import SettingsPromptTab from '@/components/model/SettingsPromptTab.vue'
import SettingsModelsTab from '@/components/model/SettingsModelsTab.vue'
import SettingsTestCard from '@/components/model/SettingsTestCard.vue'

type SettingsTabKey = 'params' | 'prompt' | 'test' | 'models'
const route = useRoute()
const api = useAiSettingsApi()

const props = withDefaults(
  defineProps<{
    /** 当前生效模型（由 ModelManageView 从共享 store 传入）：用于在其他 tab 切换生效模型后刷新「当前生效」标记 */
    activeModel?: string
  }>(),
  { activeModel: '' },
)

const overview = ref<ModelConfigOverview | null>(null)
const config = ref<AiConfigData | null>(null)
const prompt = ref<PromptData | null>(null)
const editingModel = ref('')
const activeTab = ref<SettingsTabKey>('params')
const loading = ref(false)
const refreshing = ref(false)
const loadError = ref('')
/** 子页上报的未保存项数：参数按字段计数，Prompt 有差异计 1 */
const dirtyCounts = reactive({ params: 0, prompt: 0 })
/** 加载失败时待重试的目标模型（overview 失败时为空，重试走完整 loadAll） */
const failedModel = ref('')
let loadSeq = 0
const models = computed(() => overview.value?.models ?? [])
const activeModelName = computed(
  () => models.value.find((m) => m.is_active)?.name || config.value?.active_model || '',
)
const editingModelInfo = computed<ModelConfigOverviewItem | null>(
  () => models.value.find((m) => m.name === editingModel.value) ?? null,
)
const modelOptions = computed(() =>
  models.value.map((m) => ({
    label: `${m.name}${m.is_active ? '（当前生效）' : ''}${m.installed ? '' : '（未安装）'}`,
    value: m.name,
  })),
)
const totalDirty = computed(() => dirtyCounts.params + dirtyCounts.prompt)
/** 作用域条提示：空模型 / Ollama 未连接 / 所选模型未安装（三选一） */
const scopeWarning = computed(() => {
  if (!models.value.length) return '暂无可用模型：请先到「模型管理」安装模型或检查 Ollama 连接。'
  if (overview.value && !overview.value.ollama_connected) {
    return 'Ollama 当前未连接：已安装模型列表可能不完整；已有配置仍可编辑，保存后待模型可用时生效。'
  }
  if (editingModelInfo.value && !editingModelInfo.value.installed) {
    return `所选模型「${editingModel.value}」当前未在 Ollama 中检测到（未安装或 Ollama 未连接）。仍可编辑与保存其参数/Prompt，待模型可用后生效。`
  }
  return ''
})

/** 初始编辑模型：URL query model（须在可用模型中）优先，否则当前激活模型，再退首个模型 */
function resolveInitialModel(ov: ModelConfigOverview): string {
  const queryModel = typeof route.query.model === 'string' ? route.query.model : ''
  if (queryModel && ov.models.some((m) => m.name === queryModel)) return queryModel
  return ov.models.find((m) => m.is_active)?.name || ov.models[0]?.name || ''
}

/** 首次加载 / 错误重试：overview → 初始模型 config + prompt */
async function loadAll() {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  failedModel.value = ''
  try {
    const ov = await api.fetchModelConfigOverview()
    if (seq !== loadSeq) return
    overview.value = ov
    if (!ov.models.length) {
      editingModel.value = ''
      config.value = null
      prompt.value = null
      return
    }
    const initial = resolveInitialModel(ov)
    failedModel.value = initial
    const [cfg, p] = await Promise.all([api.fetchConfig(initial), api.fetchPrompt(initial)])
    if (seq !== loadSeq) return
    editingModel.value = initial
    config.value = cfg
    prompt.value = p
    failedModel.value = ''
  } catch (e) {
    if (seq !== loadSeq) return
    loadError.value = getApiErrorMessage(e, '请稍后重试')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 切换编辑模型（不切换激活模型）；成功后按需切到指定子页 */
async function switchModel(model: string, nextTab?: SettingsTabKey) {
  if (!model || model === editingModel.value) return
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  failedModel.value = model
  try {
    const [cfg, p] = await Promise.all([api.fetchConfig(model), api.fetchPrompt(model)])
    if (seq !== loadSeq) return
    editingModel.value = model
    config.value = cfg
    prompt.value = p
    failedModel.value = ''
    // 只有切成功后才清 dirty：请求失败时子页仍停在原模型、草稿未丢，
    // 父级计数必须保留，否则后续切模型/离开路由不再确认。
    dirtyCounts.params = 0
    dirtyCounts.prompt = 0
    if (nextTab) activeTab.value = nextTab
  } catch (e) {
    if (seq !== loadSeq) return
    loadError.value = getApiErrorMessage(e, '请稍后重试')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 有未保存修改时先确认；取消则保持当前模型 */
function confirmSwitch(next: string, nextTab?: SettingsTabKey) {
  const run = () => void switchModel(next, nextTab)
  if (totalDirty.value > 0) {
    Modal.confirm({
      title: '切换编辑模型',
      content: `当前有 ${totalDirty.value} 项未保存的修改，切换模型后将丢弃这些修改。确定切换到「${next}」吗？`,
      okText: '丢弃并切换',
      cancelText: '取消',
      onOk: run,
    })
    return
  }
  run()
}
function handleModelChange(value: unknown) {
  const next = typeof value === 'string' ? value : ''
  if (!next || next === editingModel.value) return
  confirmSwitch(next)
}
function handleEditModel(name: string) {
  if (name === editingModel.value) {
    activeTab.value = 'params'
    return
  }
  confirmSwitch(name, 'params')
}

/** 参数/Prompt 保存或清除后刷新 overview 与对应数据（不互相覆盖另一页未保存草稿） */
async function refreshAfterChange(kind: 'config' | 'prompt') {
  const model = editingModel.value
  if (!model) return
  refreshing.value = true
  try {
    const [ovRes, dataRes] = await Promise.allSettled([
      api.fetchModelConfigOverview(),
      kind === 'config' ? api.fetchConfig(model) : api.fetchPrompt(model),
    ])
    if (editingModel.value !== model) return
    if (ovRes.status === 'fulfilled') overview.value = ovRes.value
    if (dataRes.status === 'fulfilled') {
      if (kind === 'config') config.value = dataRes.value as AiConfigData
      else prompt.value = dataRes.value as PromptData
    }
    const failed = [ovRes, dataRes].find((r) => r.status === 'rejected') as
      PromiseRejectedResult | undefined
    if (failed) {
      Message.error(
        getApiErrorMessage(
          failed.reason,
          kind === 'config' ? '刷新参数配置失败' : '刷新 Prompt 配置失败',
        ),
      )
    }
  } finally {
    refreshing.value = false
  }
}

/** 模型配置页清除/复制后刷新 overview，并在受影响模型正被编辑时刷新其 config/prompt */
async function handleModelsChanged(payload: ModelConfigChangePayload) {
  const { model, kind } = payload
  const needConfig = model === editingModel.value && (kind === 'config' || kind === 'copy')
  const needPrompt = model === editingModel.value && (kind === 'prompt' || kind === 'copy')
  refreshing.value = true
  try {
    const [ovRes, cfgRes, promptRes] = await Promise.allSettled([
      api.fetchModelConfigOverview(),
      needConfig ? api.fetchConfig(model) : Promise.resolve(null),
      needPrompt ? api.fetchPrompt(model) : Promise.resolve(null),
    ])
    if (ovRes.status === 'fulfilled') overview.value = ovRes.value
    if (cfgRes.status === 'fulfilled' && cfgRes.value && editingModel.value === model) {
      config.value = cfgRes.value
    }
    if (promptRes.status === 'fulfilled' && promptRes.value && editingModel.value === model) {
      prompt.value = promptRes.value
    }
    const failed = [ovRes, cfgRes, promptRes].find((r) => r.status === 'rejected') as
      PromiseRejectedResult | undefined
    if (failed) Message.error(getApiErrorMessage(failed.reason, '刷新模型配置失败'))
  } finally {
    refreshing.value = false
  }
}

// 离开路由：有未保存修改时确认（取消留在本页，确认才放行）
onBeforeRouteLeave((_to, _from, next) => {
  if (totalDirty.value === 0) {
    next()
    return
  }
  Modal.confirm({
    title: '离开参数调优页',
    content: `当前有 ${totalDirty.value} 项未保存的修改，离开后将丢失。确定离开吗？`,
    okText: '丢弃并离开',
    cancelText: '留在本页',
    onOk: () => next(),
    onCancel: () => next(false),
  })
})
onMounted(() => {
  void loadAll()
})

// 在其他 tab 切换生效模型后，仅刷新 overview 的「当前生效」标记；不改编辑对象、不清未保存草稿
watch(
  () => props.activeModel,
  async (next) => {
    if (!next || !overview.value) return
    if (overview.value.models.some((m) => m.is_active && m.name === next)) return
    try {
      overview.value = await api.fetchModelConfigOverview()
    } catch {
      /* 刷新失败保留旧列表，不打断当前编辑 */
    }
  },
)
</script>

<template>
  <div class="settings-panel">
    <!-- 加载失败：中文错误态 + 重试 -->
    <a-card v-if="loadError" size="small">
      <a-alert type="error" title="加载分析配置失败">
        {{ loadError }}
      </a-alert>
      <div style="margin-top: 12px">
        <a-button type="primary" @click="failedModel ? switchModel(failedModel) : loadAll()"
          >重试</a-button
        >
      </div>
    </a-card>

    <!-- 首次加载 / 空数据 -->
    <a-card v-else-if="!overview" size="small">
      <a-spin v-if="loading" tip="正在加载分析配置..." />
      <template v-else>
        <a-empty description="暂无分析配置数据" />
        <div style="margin-top: 12px">
          <a-button type="primary" @click="failedModel ? switchModel(failedModel) : loadAll()"
            >重试</a-button
          >
        </div>
      </template>
    </a-card>

    <template v-else>
      <!-- 作用域条 -->
      <div
        class="scope-bar"
        style="
          background: var(--sheet);
          border: 1px solid var(--line);
          border-radius: var(--radius-lg);
          padding: 12px 16px;
          margin-bottom: 12px;
        "
      >
        <div style="display: flex; align-items: center; flex-wrap: wrap; gap: 8px 10px">
          <h3 style="margin: 0; font-size: 15px; font-weight: 600; color: var(--ink)">
            分析配置与调优
          </h3>
          <span style="font-size: 12px; color: var(--ink-2); white-space: nowrap">编辑模型</span>
          <a-select
            :model-value="editingModel || undefined"
            :options="modelOptions"
            placeholder="选择要编辑的模型"
            allow-search
            :disabled="!models.length || loading"
            style="width: 280px; max-width: 100%"
            @change="handleModelChange"
          />
          <a-tag v-if="editingModelInfo?.is_active" color="green" size="small">当前生效</a-tag>
          <a-tag v-if="editingModelInfo && !editingModelInfo.installed" color="orange" size="small"
            >未安装</a-tag
          >
          <a-tag :color="totalDirty > 0 ? 'orange' : 'gray'" size="small">
            未保存 {{ totalDirty }} 项
          </a-tag>
        </div>
        <p style="margin: 8px 0 0; font-size: 12px; color: var(--ink-3); line-height: 1.7">
          当前生效模型：<strong style="color: var(--ink-2); font-weight: 600">{{
            activeModelName || '未知'
          }}</strong
          >；编辑对象仅影响所选模型，不会切换生效模型。切换生效模型请到「模型管理」。
        </p>
        <a-alert v-if="scopeWarning" type="warning" style="margin-top: 8px">
          {{ scopeWarning }}
        </a-alert>
      </div>

      <a-spin :loading="loading" style="display: block">
        <a-tabs v-model:active-key="activeTab" type="line">
          <a-tab-pane key="params" title="参数与采样">
            <SettingsParamsTab
              :key="`params-${editingModel}`"
              :config="config"
              :saving="refreshing"
              @dirty-change="(count: number) => (dirtyCounts.params = count)"
              @saved="refreshAfterChange('config')"
            />
          </a-tab-pane>
          <a-tab-pane key="prompt" title="分析 Prompt">
            <SettingsPromptTab
              :key="`prompt-${editingModel}`"
              :model="editingModel"
              :prompt="prompt"
              :saving="refreshing"
              @dirty-change="(count: number) => (dirtyCounts.prompt = count)"
              @saved="refreshAfterChange('prompt')"
            />
          </a-tab-pane>
          <a-tab-pane key="test" title="试跑">
            <SettingsTestCard
              :key="`test-${editingModel}`"
              :model="editingModel"
              :has-unsaved="totalDirty > 0"
            />
          </a-tab-pane>
          <a-tab-pane key="models" title="模型配置">
            <SettingsModelsTab
              :overview="overview"
              :loading="refreshing"
              :has-unsaved="totalDirty > 0"
              @edit="handleEditModel"
              @changed="handleModelsChanged"
            />
          </a-tab-pane>
        </a-tabs>
      </a-spin>
    </template>
  </div>
</template>
