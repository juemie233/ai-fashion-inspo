<script setup lang="ts">
/** 参数调优 → 「分析 Prompt」子页：按所选模型编辑 Prompt、恢复默认与版本历史。
 *
 * 第一批保持现有版本历史能力（保存版本 / 列表 / 回滚确认），按所选模型调用；
 * hash 版本升级、备注、diff 与恢复确认在第二批。保存/恢复/回滚成功后 emit('saved')
 * 由父容器刷新 prompt/overview。
 */

import { computed, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatDateTime } from '@/utils/format'
import {
  useAiSettingsApi,
  type PromptData,
  type PromptVersion,
} from '@/composables/useAiSettingsApi'

const props = withDefaults(
  defineProps<{
    /** 当前编辑模型名（用于 query/body 指定模型） */
    model: string
    /** 当前模型 Prompt 数据（含 is_custom / prompt_version / default_prompt_version）；null 显示空态 */
    prompt: PromptData | null
    /** 父级刷新中（与内部保存状态取或，用于禁用重复提交） */
    saving?: boolean
  }>(),
  { saving: false },
)

const emit = defineEmits<{
  /** 未保存修改项数变化（Prompt 有差异时为 1，否则 0） */
  (e: 'dirty-change', count: number): void
  /** 保存 Prompt / 恢复默认 / 回滚 / 保存版本成功，父级应刷新 prompt/overview */
  (e: 'saved'): void
}>()

const api = useAiSettingsApi()

const editedPrompt = ref('')
const baseline = ref('')
const savingLocal = ref(false)
const restoring = ref(false)
const versionSaving = ref(false)
const rollingBack = ref(false)

const versionsVisible = ref(false)
const versionsLoading = ref(false)
const versionsError = ref('')
const versions = ref<PromptVersion[]>([])

const busy = computed(() => savingLocal.value || props.saving)
const dirtyCount = computed(() => (editedPrompt.value !== baseline.value ? 1 : 0))
const isCustom = computed(() => props.prompt?.is_custom ?? false)
const charCount = computed(() => editedPrompt.value.length)
const canSave = computed(
  () =>
    !!props.prompt && editedPrompt.value.trim().length > 0 && dirtyCount.value > 0 && !busy.value,
)
const canRestore = computed(() => isCustom.value && !busy.value && !restoring.value)

/** 用最新 prompt 数据重置编辑内容与基线（模型切换 / 父级刷新后调用） */
watch(
  () => props.prompt,
  (p) => {
    editedPrompt.value = p?.prompt ?? ''
    baseline.value = p?.prompt ?? ''
  },
  { immediate: true },
)

watch(dirtyCount, (count) => emit('dirty-change', count))

/** 版本时间解析后端带时区的 UTC 字符串并转本地展示；旧数据无时区也按浏览器本地解析。 */
function formatVersionTime(savedAt: string): string {
  if (!savedAt) return '时间未知'
  const formatted = formatDateTime(savedAt)
  return formatted && formatted !== '-' ? formatted : '时间未知'
}

/** 保存 Prompt：PUT /ai/prompt?model=，body 为 Prompt 原文 */
async function handleSave(): Promise<boolean> {
  if (!props.prompt || busy.value) return false
  if (!editedPrompt.value.trim()) {
    Message.warning('Prompt 不能为空')
    return false
  }
  if (dirtyCount.value === 0) {
    Message.info('没有需要保存的修改')
    return false
  }
  savingLocal.value = true
  try {
    const data = await api.savePrompt(props.model, editedPrompt.value)
    baseline.value = editedPrompt.value
    Message.success(
      `Prompt 已保存（模型 ${data.model || props.model}，${editedPrompt.value.length} 字符），将在下一次 AI 分析时生效`,
    )
    emit('saved')
    return true
  } catch (e) {
    Message.error(getApiErrorMessage(e, '保存 Prompt 失败'))
    return false
  } finally {
    savingLocal.value = false
  }
}

/** 撤销未保存修改：回到上次保存（或刚加载）的 Prompt */
function handleResetChanges() {
  if (dirtyCount.value === 0 || busy.value) return
  editedPrompt.value = baseline.value
  Message.info('已撤销未保存的修改')
}

/** 恢复默认 Prompt：仅自定义时可用；确认后 DELETE /ai/prompt?model=（幂等） */
function handleRestoreDefault() {
  if (!props.prompt || !isCustom.value || busy.value || restoring.value) return
  const model = props.model
  Modal.confirm({
    title: '恢复默认 Prompt',
    content: `将删除模型「${model}」的自定义 Prompt，回退到全局默认 Prompt；当前编辑内容与未保存修改都会丢失。确定继续？`,
    okText: '确认恢复默认',
    cancelText: '取消',
    onOk: () => doRestoreDefault(model),
  })
}

async function doRestoreDefault(model: string) {
  restoring.value = true
  try {
    const data = await api.resetPrompt(model)
    const nextPrompt = data.prompt ?? ''
    editedPrompt.value = nextPrompt
    baseline.value = nextPrompt
    const baseMessage = data.message || '已恢复默认 Prompt'
    Message.success(`${baseMessage}；当前继承全局默认 Prompt`)
    emit('saved')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '恢复默认 Prompt 失败'))
  } finally {
    restoring.value = false
  }
}

/** 读取当前模型的版本历史（最新在前；index 0 = 最新版本，保持后端旧语义） */
async function loadVersions() {
  if (!props.model) {
    versions.value = []
    return
  }
  versionsLoading.value = true
  versionsError.value = ''
  try {
    const data = await api.fetchPromptVersions(props.model)
    versions.value = data.versions ?? []
  } catch (e) {
    versionsError.value = getApiErrorMessage(e, '加载版本历史失败')
    Message.error(versionsError.value)
  } finally {
    versionsLoading.value = false
  }
}

async function toggleVersions() {
  versionsVisible.value = !versionsVisible.value
  if (versionsVisible.value) await loadVersions()
}

/**
 * 保存版本：版本记录应反映当前 Prompt；有未保存修改时先保存 Prompt 再 save-version，
 * 随后展开并刷新版本历史（与旧逻辑一致）。
 */
async function handleSaveVersion() {
  if (!props.prompt || busy.value || versionSaving.value) return
  if (!editedPrompt.value.trim()) {
    Message.warning('Prompt 不能为空')
    return
  }
  versionSaving.value = true
  try {
    if (dirtyCount.value > 0) {
      const saved = await handleSave()
      if (!saved) return
    }
    await api.savePromptVersion(props.model)
    versionsVisible.value = true
    Message.success('当前 Prompt 已保存为版本')
    await loadVersions()
  } catch (e) {
    Message.error(getApiErrorMessage(e, '保存版本失败'))
  } finally {
    versionSaving.value = false
  }
}

/** 回滚版本：先确认；取消不调用后端 */
function handleRollback(index: number) {
  if (busy.value || rollingBack.value) return
  const versionNo = versions.value.length - index
  Modal.confirm({
    title: '回滚 Prompt 版本',
    content: `确定回滚到版本 #${versionNo} 吗？该模型的当前 Prompt 与未保存的修改都会被覆盖。`,
    okText: '确认回滚',
    cancelText: '取消',
    onOk: () => doRollback(index),
  })
}

async function doRollback(index: number) {
  rollingBack.value = true
  try {
    const data = await api.rollbackPrompt(index, props.model)
    const nextPrompt = data.prompt ?? ''
    editedPrompt.value = nextPrompt
    baseline.value = nextPrompt
    Message.success(data.message || '已回滚 Prompt')
    emit('saved')
    await loadVersions()
  } catch (e) {
    Message.error(getApiErrorMessage(e, '回滚 Prompt 失败'))
  } finally {
    rollingBack.value = false
  }
}
</script>

<template>
  <a-card title="分析 Prompt" size="small">
    <template #extra>
      <span v-if="prompt" class="muted">编辑模型：{{ model }}</span>
    </template>

    <a-empty v-if="!prompt" description="暂无 Prompt 数据，请先选择可用模型" />
    <template v-else>
      <div class="prompt-meta">
        <a-tag :color="isCustom ? 'arcoblue' : 'green'" size="small">
          {{ isCustom ? '自定义 Prompt' : '继承全局默认 Prompt' }}
        </a-tag>
        <span class="meta-item">
          当前版本：<code data-hash="current">{{ prompt.prompt_version }}</code>
        </span>
        <span class="meta-item">
          默认版本：<code data-hash="default">{{ prompt.default_prompt_version }}</code>
        </span>
        <span class="meta-item">字符数：{{ charCount }}</span>
        <span v-if="dirtyCount > 0" class="meta-item dirty">未保存 {{ dirtyCount }} 项</span>
      </div>

      <p class="hint-text">
        Prompt 按模型独立保存（prompt_configs.json）；修改仅影响模型「{{ model }}」后续的 AI
        分析结果，不会切换当前生效模型。改动后建议先到「试跑」子页验证效果。
      </p>

      <a-textarea
        v-model="editedPrompt"
        :auto-size="{ minRows: 10, maxRows: 24 }"
        placeholder="输入 AI 分析 Prompt..."
        style="font-family: monospace; font-size: 13px"
      />

      <div class="action-bar">
        <a-space wrap>
          <a-button type="primary" :loading="busy" :disabled="!canSave" @click="handleSave"
            >保存 Prompt</a-button
          >
          <a-button :disabled="dirtyCount === 0 || busy" @click="handleResetChanges"
            >撤销修改</a-button
          >
          <a-button :loading="restoring" :disabled="!canRestore" @click="handleRestoreDefault"
            >恢复默认 Prompt</a-button
          >
        </a-space>
        <span class="dirty-hint">
          {{ dirtyCount > 0 ? `未保存 ${dirtyCount} 项修改` : '当前无未保存修改' }}
        </span>
      </div>

      <p class="hint-text note">
        「恢复默认 Prompt」仅在当前为自定义 Prompt 时可用：删除该模型的自定义 Prompt，回退到全局默认
        Prompt（只读）。
      </p>

      <a-divider style="margin: 12px 0" />

      <div class="version-toolbar">
        <a-space wrap>
          <a-button
            size="small"
            :loading="versionSaving"
            :disabled="busy || versionSaving || !editedPrompt.trim()"
            @click="handleSaveVersion"
            >保存版本</a-button
          >
          <a-button size="small" @click="toggleVersions">
            {{ versionsVisible ? '隐藏历史' : '版本历史' }}
            {{ versions.length > 0 ? `（${versions.length}）` : '' }}
          </a-button>
        </a-space>
        <span class="hint-text" style="margin: 0">
          版本历史按模型独立读写；存在未保存修改时会先保存 Prompt 再记录版本。
        </span>
      </div>

      <div v-if="versionsVisible" class="prompt-versions">
        <div v-if="versionsLoading" class="version-hint">正在加载版本历史...</div>
        <div v-else-if="versionsError" class="version-hint error">
          {{ versionsError }}
          <a-button size="mini" style="margin-left: 8px" @click="loadVersions">重试</a-button>
        </div>
        <template v-else-if="versions.length">
          <div v-for="(v, i) in versions" :key="i" class="version-row">
            <span class="version-text">
              版本 #{{ versions.length - i }} — {{ formatVersionTime(v.saved_at) }}（{{ v.length }}
              字符）
            </span>
            <a-button
              size="mini"
              :loading="rollingBack"
              :disabled="busy || rollingBack"
              @click="handleRollback(i)"
              >回滚</a-button
            >
          </div>
        </template>
        <div v-else class="version-hint">暂无版本历史，修改 Prompt 后点击「保存版本」创建</div>
      </div>
    </template>
  </a-card>
</template>

<style scoped>
.muted {
  font-size: 12px;
  color: var(--ink-3);
}
.prompt-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin-bottom: 8px;
}
.meta-item {
  font-size: 12px;
  color: var(--ink-2);
  white-space: nowrap;
}
.meta-item code {
  font-size: 12px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  padding: 1px 4px;
  color: var(--ink);
}
.meta-item.dirty {
  color: var(--seal);
}
.hint-text {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.7;
  margin: 0 0 10px;
}
.hint-text.note {
  margin-top: 8px;
}
.action-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-top: 12px;
}
.dirty-hint {
  font-size: 12px;
  color: var(--ink-3);
}
.version-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.prompt-versions {
  margin-top: 8px;
  max-height: 220px;
  overflow-y: auto;
}
.version-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 8px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  margin-bottom: 4px;
  font-size: 12px;
}
.version-text {
  white-space: nowrap;
  color: var(--ink-2);
}
.version-hint {
  font-size: 12px;
  color: var(--ink-3);
  margin-top: 4px;
}
.version-hint.error {
  color: var(--seal);
}
</style>
