<script setup lang="ts">
/** 数据维护面板：重置所有数据（从参数调优页迁入 /admin「数据维护」）。
 *
 * 三步确认（按钮 → Popconfirm → 输入 DELETE）后调用 `DELETE /ai/reset`；
 * 成功后刷新模型 store 与标签 store（原设置页还会刷新 settings/prompt，
 * 但调参内容已迁出本组件），并 emit `reset` 供父页面刷新概览统计。
 */

import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { resetAllData } from '@/api/admin'
import { getApiErrorMessage } from '@/utils/apiError'
import { useAiModelsStore } from '@/stores/aiModels'
import { useTagsStore } from '@/stores/tags'

const emit = defineEmits<{
  /** 重置成功：父页面据此刷新概览统计 / 疑似 AI 列表等自身数据 */
  reset: []
}>()

const aiModelsStore = useAiModelsStore()
const tagsStore = useTagsStore()

// 三步确认：按钮 → 第一次 popconfirm → 输入 DELETE 强确认
const resetStep = ref(0)
const resetting = ref(false)
const resetConfirmText = ref('')
const RESET_CONFIRM_WORD = 'DELETE'

function startReset() {
  resetStep.value = 1
}

function cancelReset() {
  resetStep.value = 0
  resetConfirmText.value = ''
}

// 第一次确认通过 → 进入输入 DELETE 的最终确认
function confirmResetStep() {
  if (resetStep.value === 1) {
    resetStep.value = 2
  }
}

/** 最终确认：输入正确文字后才真正调用重置接口 */
async function executeReset() {
  if (resetConfirmText.value !== RESET_CONFIRM_WORD || resetting.value) return
  resetting.value = true
  // 请求期间收起确认步骤，仅保留「重置中」加载态（失败后可重新走三步确认）
  resetStep.value = 0
  try {
    const data = await resetAllData()
    Message.success(
      data.snapshot
        ? `${data.message || '所有数据已重置'}（已自动保留重置前快照，保留 7 天）`
        : data.message || '所有数据已重置',
    )
    // 刷新共享 store，避免其它页面继续显示重置前的旧标签/模型状态；失败各自内部降级，不误报重置失败
    void aiModelsStore.refreshModels()
    void tagsStore.load(true)
    emit('reset')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '重置所有数据失败'))
  } finally {
    resetting.value = false
    resetConfirmText.value = ''
  }
}
</script>

<template>
  <a-card title="重置所有数据" size="small" class="danger-card">
    <template #extra>
      <a-tag color="red" size="small">危险操作</a-tag>
    </template>

    <p class="danger-desc">
      将清空数据库中的素材、标签、人物、分析记录、采集任务与定时计划，并删除全部照片、视频、关键帧与向量文件。
      <strong>此操作不可恢复，请务必确认已做好备份！</strong>
    </p>
    <p class="danger-desc">
      执行前系统会自动生成重置前快照并保留 7
      天（仅作误操作兜底）；数据备份与最近备份记录见「任务管理」页的「数据备份」卡片。
    </p>

    <div class="step-hint">
      为防止误操作，重置需完成三步确认：① 点击「重置所有数据」→ ② 在弹出的确认框中确认 → ③ 输入
      <code>{{ RESET_CONFIRM_WORD }}</code> 后点击「确认重置」。
    </div>

    <div class="reset-flow">
      <a-button
        v-if="resetStep === 0"
        status="danger"
        :loading="resetting"
        :disabled="resetting"
        @click="startReset"
      >
        重置所有数据
      </a-button>

      <a-popconfirm
        v-if="resetStep === 1"
        content="此操作将清空数据库和所有照片文件，且不可恢复！请再次确认。"
        :ok-button-props="{ type: 'primary', status: 'danger' }"
        @ok="confirmResetStep"
        @cancel="cancelReset"
      >
        <a-button status="danger">第一次确认：确定要删除所有数据吗？</a-button>
      </a-popconfirm>

      <div v-if="resetStep === 2" class="final-confirm">
        <p class="final-warning">
          最后确认：此操作不可恢复！请在下方输入
          <code class="confirm-word">{{ RESET_CONFIRM_WORD }}</code>
          以继续。
        </p>
        <a-space align="center">
          <a-input
            v-model="resetConfirmText"
            :placeholder="`输入 ${RESET_CONFIRM_WORD}`"
            style="width: 180px"
            allow-clear
            @press-enter="executeReset"
          />
          <a-button
            type="primary"
            status="danger"
            :disabled="resetConfirmText !== RESET_CONFIRM_WORD"
            :loading="resetting"
            @click="executeReset"
          >
            确认重置
          </a-button>
          <a-button :disabled="resetting" @click="cancelReset">取消</a-button>
        </a-space>
      </div>

      <p v-if="resetting" class="resetting-hint">正在删除所有数据，请稍候，切勿刷新或关闭页面…</p>
    </div>
  </a-card>
</template>

<style scoped>
.danger-card {
  border-color: var(--seal);
}

.danger-card :deep(.arco-card-header) {
  border-bottom-color: var(--seal-soft);
}

.danger-desc {
  margin: 0 0 8px;
  font-size: var(--type-13);
  line-height: 1.8;
  color: var(--ink-2);
}

.danger-desc strong {
  color: var(--seal);
}

.step-hint {
  padding: 8px 10px;
  margin: 12px 0;
  font-size: var(--type-12);
  line-height: 1.8;
  color: var(--ink-2);
  background: var(--sheet-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

.step-hint code,
.confirm-word {
  padding: 0 4px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  font-weight: 600;
  color: var(--seal);
  background: var(--seal-soft);
  border-radius: var(--radius-sm);
}

.reset-flow {
  margin-top: 12px;
}

.final-confirm {
  margin-top: 4px;
}

.final-warning {
  margin: 0 0 8px;
  font-size: var(--type-13);
  line-height: 1.8;
  color: var(--seal);
}

.resetting-hint {
  margin: 10px 0 0;
  font-size: var(--type-12);
  color: var(--seal);
}
</style>
