<script setup lang="ts">
/** 参数调优 → 「分析 Prompt」子页：全局提示词库 CRUD + 当前模型提示词绑定。
 *
 * 全局词库：新建 / 编辑 / 复制 / 删除命名提示词；正文每次变化由后端自动保留
 * 隐藏内容快照，供旧分析日志还原当时提示词。模型只绑定其中一条或继承只读系统
 * 默认 Prompt。删除仍被模型绑定的提示词会被后端拒绝（前端同步禁用并提示）。
 */

import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatDateTime } from '@/utils/format'
import {
  useAiSettingsApi,
  type PromptData,
  type PromptLibraryItem,
} from '@/composables/useAiSettingsApi'

const props = withDefaults(
  defineProps<{
    /** 当前编辑模型名 */
    model: string
    /** 当前模型提示词数据（含绑定信息）；null 显示空态 */
    prompt: PromptData | null
    /** 父级刷新中 */
    saving?: boolean
  }>(),
  { saving: false },
)

const emit = defineEmits<{
  /** 未保存修改项数变化（提示词编辑器有差异时为 1，否则 0） */
  (e: 'dirty-change', count: number): void
  /** 提示词库或模型绑定发生变化，父级应刷新 prompt/overview */
  (e: 'saved'): void
}>()

const api = useAiSettingsApi()

const prompts = ref<PromptLibraryItem[]>([])
const libraryLoading = ref(false)
const libraryError = ref('')
const libraryReady = ref(false)
const keyword = ref('')
const selectedId = ref<number | null>(null)
const isNew = ref(false)
const editing = ref(false)
const savingLocal = ref(false)
const bindingId = ref<number | null>(null)
const resetting = ref(false)

const form = reactive({ name: '', note: '', content: '' })
const baseline = reactive({ name: '', note: '', content: '' })

const filteredPrompts = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  if (!text) return prompts.value
  return prompts.value.filter(
    (item) =>
      item.name.toLowerCase().includes(text) ||
      item.note.toLowerCase().includes(text) ||
      item.content.toLowerCase().includes(text),
  )
})

const isCustom = computed(() => props.prompt?.is_custom ?? false)
const busy = computed(() => savingLocal.value || props.saving)
const formDirty = computed(() => {
  if (!editing.value) return false
  if (isNew.value) {
    return form.name.trim() !== '' || form.note.trim() !== '' || form.content.trim() !== ''
  }
  return (
    form.name !== baseline.name || form.note !== baseline.note || form.content !== baseline.content
  )
})
const canSave = computed(
  () =>
    !busy.value && form.name.trim().length > 0 && form.content.trim().length > 0 && formDirty.value,
)
const editingTitle = computed(() =>
  isNew.value ? '新建提示词' : `编辑提示词：${baseline.name || `#${selectedId.value ?? ''}`}`,
)

watch(formDirty, (dirty) => emit('dirty-change', dirty ? 1 : 0), { immediate: true })

/** 用词库记录填充编辑器 */
function fillForm(item: PromptLibraryItem): void {
  baseline.name = item.name
  baseline.note = item.note
  baseline.content = item.content
  form.name = item.name
  form.note = item.note
  form.content = item.content
}

function clearForm(): void {
  baseline.name = ''
  baseline.note = ''
  baseline.content = ''
  form.name = ''
  form.note = ''
  form.content = ''
}

async function loadLibrary(options: { openBound?: boolean } = {}) {
  const openBound = options.openBound !== false
  libraryLoading.value = true
  libraryError.value = ''
  libraryReady.value = false
  try {
    const data = await api.fetchPrompts()
    prompts.value = data.items ?? []
    libraryReady.value = true
    // 首次加载：默认打开当前模型绑定的提示词，便于直接编辑
    if (openBound && !editing.value && !isNew.value && props.prompt?.prompt_id != null) {
      const bound = prompts.value.find((item) => item.id === props.prompt?.prompt_id)
      if (bound) openPrompt(bound)
    }
  } catch (e) {
    libraryError.value = getApiErrorMessage(e, '加载提示词库失败')
    Message.error(libraryError.value)
  } finally {
    libraryLoading.value = false
  }
}

/**
 * props.prompt 可能晚于 onMounted 的 loadLibrary 返回（父组件先设 overview
 * 再拉 prompt）：提示词库就绪后补一次自动打开，修复首次进入不自动打开绑定模板的竞态。
 * 若外部（模型配置页）切换了绑定，列表已就绪时也重新拉列表同步 used_by_models。
 */
watch(
  () => props.prompt?.prompt_id ?? null,
  (id) => {
    if (id == null || !libraryReady.value) return
    const bound = prompts.value.find((item) => item.id === id)
    if (!bound) {
      void loadLibrary({ openBound: false })
      return
    }
    if (!editing.value && !isNew.value) openPrompt(bound)
  },
)

function openPrompt(item: PromptLibraryItem): void {
  selectedId.value = item.id
  isNew.value = false
  editing.value = true
  fillForm(item)
}

function discardAndRun(run: () => void): void {
  if (!formDirty.value) {
    run()
    return
  }
  Modal.confirm({
    title: '放弃未保存修改',
    content: '当前提示词编辑内容尚未保存，继续后这些修改会丢失。确定继续吗？',
    okText: '放弃并继续',
    cancelText: '取消',
    onOk: run,
  })
}

function selectPrompt(item: PromptLibraryItem): void {
  if (selectedId.value === item.id && !isNew.value) return
  discardAndRun(() => openPrompt(item))
}

function startCreate(): void {
  discardAndRun(() => {
    selectedId.value = null
    isNew.value = true
    editing.value = true
    clearForm()
  })
}

function cancelEdit(): void {
  discardAndRun(() => {
    editing.value = false
    isNew.value = false
    selectedId.value = null
    clearForm()
  })
}

function resetEditor(): void {
  if (!formDirty.value || busy.value) return
  let item: PromptLibraryItem | undefined
  if (!isNew.value && selectedId.value != null) {
    item = prompts.value.find((record) => record.id === selectedId.value)
  }
  if (item) fillForm(item)
  else clearForm()
  Message.info('已撤销未保存的修改')
}

function fillFromDefault(): void {
  if (!props.prompt?.default_prompt) return
  form.content = props.prompt.default_prompt
}

/** 新建/保存提示词（正文变化时后端自动追加隐藏快照） */
async function handleSave(): Promise<void> {
  if (busy.value) return
  if (!form.name.trim()) {
    Message.warning('提示词名称不能为空')
    return
  }
  if (!form.content.trim()) {
    Message.warning('提示词正文不能为空')
    return
  }
  if (!formDirty.value) {
    Message.info('没有需要保存的修改')
    return
  }
  savingLocal.value = true
  try {
    if (isNew.value) {
      const created = await api.createPrompt({
        name: form.name.trim(),
        note: form.note.trim(),
        content: form.content,
      })
      prompts.value = [...prompts.value, created]
      selectedId.value = created.id
      isNew.value = false
      fillForm(created)
      Message.success(`提示词「${created.name}」已创建`)
    } else if (selectedId.value != null) {
      const updated = await api.updatePrompt(selectedId.value, {
        name: form.name.trim(),
        note: form.note.trim(),
        content: form.content,
      })
      prompts.value = prompts.value.map((item) => (item.id === updated.id ? updated : item))
      fillForm(updated)
      Message.success(`提示词「${updated.name}」已保存，旧内容已保留为隐藏快照`)
    }
    emit('saved')
  } catch (e) {
    Message.error(getApiErrorMessage(e, isNew.value ? '新建提示词失败' : '保存提示词失败'))
  } finally {
    savingLocal.value = false
  }
}

async function duplicatePrompt(item: PromptLibraryItem): Promise<void> {
  if (busy.value) return
  try {
    const created = await api.copyPrompt(item.id)
    prompts.value = [...prompts.value, created]
    Message.success(`已复制为「${created.name}」`)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '复制提示词失败'))
  }
}

function confirmDelete(item: PromptLibraryItem): void {
  if (item.used_by_models.length > 0 || busy.value) return
  Modal.confirm({
    title: '删除提示词',
    content: `确定删除提示词「${item.name}」吗？删除后旧分析记录仍保留隐藏内容快照，但该提示词不能再被选用。`,
    okText: '确认删除',
    cancelText: '取消',
    onOk: () => doDelete(item),
  })
}

async function doDelete(item: PromptLibraryItem): Promise<void> {
  try {
    await api.deletePrompt(item.id)
    prompts.value = prompts.value.filter((record) => record.id !== item.id)
    if (selectedId.value === item.id) {
      editing.value = false
      selectedId.value = null
      clearForm()
    }
    Message.success(`提示词「${item.name}」已删除`)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '删除提示词失败'))
  }
}

/** 把提示词设为当前模型绑定 */
async function bindToModel(item: PromptLibraryItem): Promise<void> {
  if (busy.value || item.id === props.prompt?.prompt_id) return
  bindingId.value = item.id
  try {
    const data = await api.bindPrompt(props.model, item.id)
    Message.success(data.message || `已设置模型「${props.model}」当前提示词为「${item.name}」`)
    emit('saved')
    // 重新拉取词库，同步各模板的 used_by_models（决定删除按钮禁用与「使用模型」展示）
    await loadLibrary({ openBound: false })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '设置当前提示词失败'))
  } finally {
    bindingId.value = null
  }
}

function confirmResetDefault(): void {
  if (!props.prompt || !isCustom.value || busy.value || resetting.value) return
  Modal.confirm({
    title: '恢复系统默认提示词',
    content: `将解除模型「${props.model}」当前的命名提示词绑定，回退到只读系统默认 Prompt；提示词库记录不会被删除。确定继续？`,
    okText: '确认恢复默认',
    cancelText: '取消',
    onOk: doResetDefault,
  })
}

async function doResetDefault(): Promise<void> {
  resetting.value = true
  try {
    const data = await api.resetPrompt(props.model)
    Message.success(data.message || '已恢复系统默认提示词')
    emit('saved')
    await loadLibrary({ openBound: false })
  } catch (e) {
    Message.error(getApiErrorMessage(e, '恢复系统默认提示词失败'))
  } finally {
    resetting.value = false
  }
}

function formatTime(value: string): string {
  const formatted = formatDateTime(value)
  return formatted && formatted !== '-' ? formatted : '时间未知'
}

onMounted(() => {
  void loadLibrary()
})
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
          {{
            isCustom ? `当前绑定：${prompt.prompt_name || '未命名提示词'}` : '继承系统默认 Prompt'
          }}
        </a-tag>
        <span class="meta-item">
          当前版本：<code data-hash="current">{{ prompt.prompt_version }}</code>
        </span>
        <span class="meta-item">
          默认版本：<code data-hash="default">{{ prompt.default_prompt_version }}</code>
        </span>
        <span class="meta-item">字符数：{{ prompt.prompt.length }}</span>
        <span v-if="formDirty" class="meta-item dirty">未保存 1 项</span>
      </div>

      <p class="hint-text">
        提示词库全局共享；模型只绑定其中一条或使用只读系统默认 Prompt。修改提示词正文只会影响后续 AI
        分析，旧分析记录通过隐藏内容快照保留当时原文。删除仍被模型绑定的提示词前需先切换绑定。
      </p>

      <a-space wrap style="margin-bottom: 10px">
        <a-button :loading="resetting" :disabled="!isCustom || busy" @click="confirmResetDefault">
          恢复系统默认提示词
        </a-button>
        <a-button type="primary" :disabled="busy" @click="startCreate">新建提示词</a-button>
      </a-space>

      <div class="library-toolbar">
        <a-input
          v-model="keyword"
          size="small"
          placeholder="搜索名称 / 备注 / 正文..."
          allow-clear
          style="max-width: 280px"
        />
        <span class="hint-text" style="margin: 0">
          共 {{ prompts.length }} 条提示词{{
            keyword.trim() ? `，匹配 ${filteredPrompts.length} 条` : ''
          }}
        </span>
        <a-button size="small" :loading="libraryLoading" @click="loadLibrary()">刷新</a-button>
      </div>

      <a-alert v-if="libraryError" type="error" style="margin-bottom: 8px">
        {{ libraryError }}
        <a-button size="mini" style="margin-left: 8px" @click="loadLibrary()">重试</a-button>
      </a-alert>

      <div class="prompt-list">
        <div v-if="libraryLoading && prompts.length === 0" class="library-hint">
          正在加载提示词库...
        </div>
        <template v-else-if="filteredPrompts.length">
          <div
            v-for="item in filteredPrompts"
            :key="item.id"
            class="prompt-item"
            :class="{ active: !isNew && selectedId === item.id }"
          >
            <div class="prompt-main" @click="selectPrompt(item)">
              <div class="prompt-name">
                {{ item.name }}
                <a-tag v-if="item.id === prompt.prompt_id" color="green" size="small"
                  >当前模型绑定</a-tag
                >
              </div>
              <div class="prompt-sub">
                {{ item.note || '无备注' }} · {{ item.content.length }} 字符 · Prompt
                {{ item.content_hash }} · 更新于 {{ formatTime(item.updated_at) }}
              </div>
              <div v-if="item.used_by_models.length" class="prompt-sub">
                使用模型：{{ item.used_by_models.join('、') }}
              </div>
            </div>
            <a-space class="prompt-actions" :size="4" wrap>
              <a-button size="small" @click="selectPrompt(item)">编辑</a-button>
              <a-button
                size="small"
                :disabled="item.id === prompt.prompt_id || busy"
                :loading="bindingId === item.id"
                @click="bindToModel(item)"
              >
                设为当前
              </a-button>
              <a-button size="small" :disabled="busy" @click="duplicatePrompt(item)">复制</a-button>
              <a-tooltip
                :content="
                  item.used_by_models.length
                    ? `仍被模型使用，需先切换绑定：${item.used_by_models.join('、')}`
                    : ''
                "
              >
                <a-button
                  size="small"
                  status="danger"
                  :disabled="item.used_by_models.length > 0 || busy"
                  @click="confirmDelete(item)"
                >
                  删除
                </a-button>
              </a-tooltip>
            </a-space>
          </div>
        </template>
        <div v-else-if="!libraryLoading" class="library-hint">
          {{ keyword.trim() ? '没有匹配的提示词' : '提示词库为空，可点击「新建提示词」创建' }}
        </div>
      </div>

      <a-card
        v-if="editing"
        :title="editingTitle"
        size="small"
        style="margin-top: 12px"
        class="prompt-editor"
      >
        <div class="form-row">
          <span class="form-label">名称</span>
          <a-input
            v-model="form.name"
            :max-length="100"
            show-word-limit
            placeholder="例如：标准穿搭标签分析"
          />
        </div>
        <div class="form-row">
          <span class="form-label">备注</span>
          <a-input
            v-model="form.note"
            :max-length="500"
            show-word-limit
            placeholder="可选：用途、适用模型或特点"
          />
        </div>
        <div class="editor-head">
          <span class="form-label">正文</span>
          <span class="char-count">{{ form.content.length }} 字符</span>
          <a-button size="mini" :disabled="!prompt.default_prompt" @click="fillFromDefault">
            填入系统默认正文
          </a-button>
        </div>
        <a-textarea
          v-model="form.content"
          :auto-size="{ minRows: 10, maxRows: 24 }"
          placeholder="输入 AI 分析 Prompt..."
          style="font-family: monospace; font-size: 13px"
        />
        <div class="action-bar">
          <a-space wrap>
            <a-button
              type="primary"
              :loading="savingLocal || saving"
              :disabled="!canSave"
              @click="handleSave"
            >
              保存
            </a-button>
            <a-button v-if="!isNew" :disabled="!formDirty || busy" @click="resetEditor">
              撤销修改
            </a-button>
            <a-button :disabled="busy" @click="cancelEdit">关闭编辑</a-button>
          </a-space>
          <span class="dirty-hint">
            {{ formDirty ? '有未保存的修改' : '当前无未保存修改' }}
          </span>
        </div>
      </a-card>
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
.library-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.library-hint {
  font-size: 12px;
  color: var(--ink-3);
  padding: 8px 0;
}
.prompt-list {
  max-height: 300px;
  overflow-y: auto;
}
.prompt-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  margin-bottom: 4px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
}
.prompt-item.active {
  border-color: rgb(var(--primary-6));
  background: var(--sheet);
}
.prompt-main {
  flex: 1;
  min-width: 0;
  cursor: pointer;
}
.prompt-name {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.prompt-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.prompt-actions {
  flex: 0 0 auto;
}
.prompt-editor :deep(.arco-card-body) {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.form-label {
  flex: 0 0 auto;
  width: 40px;
  font-size: 12px;
  color: var(--ink-2);
}
.editor-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.char-count {
  margin-right: auto;
  font-size: 12px;
  color: var(--ink-3);
}
.action-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-top: 4px;
}
.dirty-hint {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
