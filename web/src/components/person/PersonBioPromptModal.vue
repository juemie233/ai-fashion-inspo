<script setup lang="ts">
/** 人物简介模板弹窗（全局）：编辑 / 保存 / 恢复默认人物简介生成 Prompt。
 *
 * 从原「参数调优」页迁入人物管理页头：模板全局共用（person_bio_prompt.json），
 * 不按模型隔离，用于「人物管理 → 详情 → 编辑 → AI 生成简介」。
 * 保存或恢复默认后回写本地状态并 emit `saved`；加载失败给出中文错误与重试。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  fetchPersonBioPrompt,
  resetPersonBioPrompt,
  updatePersonBioPrompt,
} from '@/api/personBioPrompt'
import { getApiErrorMessage } from '@/utils/apiError'

const props = defineProps<{
  /** 弹窗开关（v-model:visible） */
  visible: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  /** 模板保存或恢复默认成功后触发（回传当前生效模板，供父组件按需刷新） */
  saved: [prompt: string]
}>()

/** 上次保存（后端生效）的模板：撤销修改与 dirty 判断的基准 */
const savedPrompt = ref('')
/** 默认模板：用于展示状态与恢复默认回填 */
const defaultPrompt = ref('')
/** 当前保存的是否为默认模板（后端 is_default；决定「恢复默认」是否禁用） */
const isDefault = ref(true)
/** 编辑中的模板 */
const editedPrompt = ref('')

const loading = ref(false)
const saving = ref(false)
const restoring = ref(false)
const loaded = ref(false)
const loadError = ref('')

// 加载序号：关闭弹窗或重复打开时让旧响应失效，避免旧模板回填到新一次打开
let loadSeq = 0

const dirty = computed(() => editedPrompt.value !== savedPrompt.value)
/** 加载中 / 保存中 / 恢复中 / 加载失败 / 尚未加载完成时，保存与恢复默认均不可用 */
const actionDisabled = computed(
  () => loading.value || saving.value || restoring.value || !!loadError.value || !loaded.value,
)
const undoDisabled = computed(() => actionDisabled.value || !dirty.value)
const restoreDisabled = computed(() => actionDisabled.value || isDefault.value)
const closeDisabled = computed(() => saving.value || restoring.value)

/** 打开弹窗时加载当前模板；关闭时丢弃进行中的旧加载结果 */
async function loadPrompt() {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  loaded.value = false
  try {
    const data = await fetchPersonBioPrompt()
    if (seq !== loadSeq || !props.visible) return
    savedPrompt.value = data.prompt
    editedPrompt.value = data.prompt
    defaultPrompt.value = data.default
    isDefault.value = data.is_default
    loaded.value = true
  } catch (e) {
    if (seq !== loadSeq || !props.visible) return
    loadError.value = getApiErrorMessage(e, '加载人物简介模板失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      void loadPrompt()
    } else {
      // 关闭后使进行中的加载结果失效；保存结果已写入后端，下次打开重新拉取
      loadSeq += 1
      loading.value = false
      loadError.value = ''
      loaded.value = false
    }
  },
  { immediate: true },
)

/** 关闭弹窗：保存/恢复默认进行中不允许关闭，避免保存结果丢失或状态错乱 */
function handleClose() {
  if (saving.value || restoring.value) return
  emit('update:visible', false)
}

/** 撤销编辑中的改动，回到上次保存的模板 */
function handleUndo() {
  if (undoDisabled.value) return
  editedPrompt.value = savedPrompt.value
  Message.info('已撤销修改，恢复为上次保存的模板')
}

/** 保存模板：非空校验（后端也会校验），提交去掉首尾空白后的内容（与后端存储口径一致） */
async function handleSave() {
  if (actionDisabled.value || saving.value) return
  const value = editedPrompt.value.trim()
  if (!value) {
    Message.warning('人物简介模板不能为空')
    return
  }
  saving.value = true
  try {
    const data = await updatePersonBioPrompt(value)
    savedPrompt.value = value
    editedPrompt.value = value
    isDefault.value = value === defaultPrompt.value
    emit('saved', value)
    Message.success(data.message || '人物简介模板已保存')
    emit('update:visible', false)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '保存人物简介模板失败'))
  } finally {
    saving.value = false
  }
}

/** 恢复默认模板（需先在 popconfirm 中确认；已是默认模板时按钮禁用） */
async function handleResetToDefault() {
  if (restoreDisabled.value || restoring.value) return
  restoring.value = true
  try {
    const data = await resetPersonBioPrompt()
    const next = data.prompt || defaultPrompt.value
    savedPrompt.value = next
    editedPrompt.value = next
    defaultPrompt.value = next
    isDefault.value = true
    emit('saved', next)
    Message.success(data.message || '已恢复默认人物简介模板')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '恢复默认人物简介模板失败'))
  } finally {
    restoring.value = false
  }
}
</script>

<template>
  <a-modal
    :visible="props.visible"
    title="AI 简介模板（全局）"
    :footer="false"
    :closable="!closeDisabled"
    :mask-closable="false"
    width="760px"
    @cancel="handleClose"
  >
    <a-spin :loading="loading" style="display: block">
      <!-- 加载失败：中文错误 + 重试（不渲染空编辑器，避免误把空模板保存下去） -->
      <div v-if="loadError" class="bio-error">
        <a-alert type="error" show-icon title="加载人物简介模板失败">
          {{ loadError }}
        </a-alert>
        <a-button size="small" style="margin-top: 12px" @click="loadPrompt">重试</a-button>
      </div>
      <template v-else>
        <p class="bio-intro">
          用于「人物管理 → 详情 → 编辑 → AI 生成简介」，所有博主与模特共用这一份全局模板（保存到
          person_bio_prompt.json）。
        </p>

        <div class="bio-placeholder-box">
          <div class="bio-placeholder-title">可用占位符（生成时自动替换）：</div>
          <ul class="bio-placeholder-list">
            <li><code>{kind}</code> 人物类型（穿搭博主 / 职业模特）</li>
            <li><code>{name}</code> 人物名称</li>
            <li><code>{platform}</code> 所在平台</li>
            <li><code>{ip_location}</code> IP 属地（可能为空）</li>
            <li><code>{top_tags}</code> 高频标签（顿号拼接，可能为空）</li>
            <li><code>{category_summary}</code> 标签类别分布（可能为空）</li>
          </ul>
        </div>

        <div class="bio-status">
          <a-tag size="small" :color="isDefault ? 'gray' : 'arcoblue'">
            {{ isDefault ? '当前为默认模板' : '当前为自定义模板' }}
          </a-tag>
          <span
            >已保存 {{ savedPrompt.length }} 字符 / 当前编辑 {{ editedPrompt.length }} 字符</span
          >
        </div>

        <a-textarea
          v-model="editedPrompt"
          class="bio-textarea"
          :auto-size="{ minRows: 10, maxRows: 22 }"
          placeholder="输入人物简介生成模板..."
          :disabled="saving || restoring"
        />
      </template>
    </a-spin>

    <div class="bio-actions">
      <a-space>
        <a-button type="primary" :loading="saving" :disabled="actionDisabled" @click="handleSave">
          保存模板
        </a-button>
        <a-button :disabled="undoDisabled" @click="handleUndo">撤销修改</a-button>
        <a-popconfirm
          content="恢复默认模板将丢弃当前自定义内容，确定继续？"
          :disabled="restoreDisabled"
          :ok-button-props="{ type: 'primary', status: 'danger' }"
          @ok="handleResetToDefault"
        >
          <a-button :disabled="restoreDisabled" :loading="restoring">恢复默认</a-button>
        </a-popconfirm>
      </a-space>
      <a-button :disabled="closeDisabled" @click="handleClose">关闭</a-button>
    </div>

    <p class="bio-tip">
      提示：保存后立即对后续「AI
      生成简介」生效；请只使用上方列出的占位符，未知占位符会在生成时报错。
    </p>
  </a-modal>
</template>

<style scoped>
.bio-intro {
  margin: 0 0 12px;
  font-size: var(--type-13);
  line-height: 1.8;
  color: var(--ink-2);
}

.bio-placeholder-box {
  padding: 10px 12px;
  margin-bottom: 12px;
  background: var(--sheet-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

.bio-placeholder-title {
  margin-bottom: 6px;
  font-size: var(--type-12);
  font-weight: 600;
  color: var(--ink-2);
}

.bio-placeholder-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px 16px;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: var(--type-12);
  line-height: 1.7;
  color: var(--ink-2);
}

.bio-placeholder-list code {
  padding: 0 4px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11px;
  color: var(--pine-deep);
  background: var(--pine-soft);
  border-radius: var(--radius-sm);
}

.bio-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: var(--type-12);
  color: var(--ink-3);
}

.bio-textarea {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 13px;
}

.bio-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
}

.bio-tip {
  margin: 10px 0 0;
  font-size: var(--type-12);
  line-height: 1.7;
  color: var(--ink-3);
}

.bio-error {
  padding: 4px 0 8px;
}

@media (max-width: 600px) {
  .bio-placeholder-list {
    grid-template-columns: 1fr;
  }
}
</style>
