<script setup lang="ts">
/** 参数调优 → 「试跑」子页：用所选模型已保存的 Prompt/参数试跑单张图，不保存记录。
 *
 * 状态、请求、流式解析与「离开页面中断请求」的清理全部随卡片走；父容器只传当前
 * 编辑模型与未保存状态。第一批试跑仍使用已保存配置（草稿试跑在第二批）。
 */

import { ref, onUnmounted } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatMs } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    /** 本次试跑使用的模型；不传时由后端回退当前激活模型（兼容旧用法） */
    model?: string
    /** 当前是否有未保存修改：仅用于提示「试跑不会使用未保存修改」 */
    hasUnsaved?: boolean
  }>(),
  { model: '', hasUnsaved: false },
)

const testInspirationId = ref('')
const testFile = ref<File | null>(null)
const testLoading = ref(false)
const testRawResponse = ref('')
const testParsed = ref<Record<string, unknown> | null>(null)
const testElapsedMs = ref(0)
const testModel = ref('')
const testCustomPrompt = ref('')

let testAbortController: AbortController | null = null

/** 当前试跑模型展示文案：未指定时明确说明由后端回退当前生效模型 */
const targetModelLabel = () => props.model || '当前生效模型'

/** 上传图片后清空素材 ID（二者互斥，优先使用上传图片） */
function onTestFileChange(_fileList: unknown, fileItem: { file?: File | null }) {
  testFile.value = fileItem?.file || null
  if (testFile.value) testInspirationId.value = ''
}

function clearTestFile() {
  testFile.value = null
}

/** 构造测试请求 query：始终带 model（若指定）；临时 Prompt 非空时一并带上 */
function buildQuery(extra: Record<string, string> = {}): string {
  const params = new URLSearchParams(extra)
  if (props.model) params.set('model', props.model)
  if (testCustomPrompt.value.trim()) params.set('custom_prompt', testCustomPrompt.value.trim())
  const query = params.toString()
  return query ? `?${query}` : ''
}

async function testAnalyze() {
  if (!testInspirationId.value.trim() && !testFile.value) return
  testLoading.value = true
  testRawResponse.value = ''
  testParsed.value = null
  testElapsedMs.value = 0
  testModel.value = ''

  try {
    const baseUrl = apiClient.defaults.baseURL || '/api'
    testAbortController = new AbortController()

    // 优先使用上传图片（multipart），否则回退到素材 ID
    let response: Response
    if (testFile.value) {
      const form = new FormData()
      form.append('file', testFile.value)
      response = await fetch(`${baseUrl}/ai/test-analyze${buildQuery()}`, {
        method: 'POST',
        body: form,
        signal: testAbortController.signal,
      })
    } else {
      const query = buildQuery({ inspiration_id: testInspirationId.value.trim() })
      response = await fetch(`${baseUrl}/ai/test-analyze${query}`, {
        method: 'POST',
        signal: testAbortController.signal,
      })
    }

    if (!response.ok) {
      let detail = '测试请求失败'
      try {
        const err = await response.json()
        detail = err.detail || detail
      } catch {
        /* 非 JSON 错误体：保留兜底文案 */
      }
      throw new Error(detail)
    }

    const reader = response.body?.getReader()
    if (!reader) throw new Error('无法读取响应流')

    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''
      for (const line of lines) {
        if (line.startsWith('data: ')) {
          try {
            const data = JSON.parse(line.slice(6))
            if (data.type === 'done') {
              testRawResponse.value = data.raw_response || ''
              testParsed.value = data.parsed || {}
              testElapsedMs.value = data.elapsed_ms || 0
              // 后端 done.model 返回实际执行的模型；老后端缺失时回退到所选模型
              testModel.value = data.model || props.model || ''
              Message.success(`测试完成 (${data.elapsed_ms}ms)`)
            } else if (data.type === 'error') {
              Message.error(data.message || '测试失败')
            }
          } catch {
            /* 忽略不完整的 SSE 行 */
          }
        }
      }
    }
  } catch (e) {
    // 卸载/离开时的主动中断不提示错误
    if ((e as { name?: string })?.name === 'AbortError') return
    Message.error(getApiErrorMessage(e, '测试请求中断'))
  } finally {
    testLoading.value = false
  }
}

// 离开页面时中断进行中的测试请求
onUnmounted(() => {
  if (testAbortController) testAbortController.abort()
})
</script>

<template>
  <a-card title="试跑（单图即时测试）" size="small">
    <p style="font-size: 12px; color: var(--ink-3); margin-bottom: 8px">
      使用当前模型已保存的 Prompt
      与参数对单张图片进行测试分析，不保存记录，不影响正式数据。当前试跑模型：{{
        targetModelLabel()
      }}。
    </p>
    <a-alert v-if="hasUnsaved" type="warning" style="margin-bottom: 12px">
      当前有未保存的修改：试跑只使用该模型已保存的 Prompt
      与参数，未保存的修改不会用于试跑（草稿试跑将在后续版本支持）。
    </a-alert>
    <a-alert v-if="!model" type="info" style="margin-bottom: 12px">
      未指定试跑模型，将使用当前生效模型；可在上方作用域条选择其他编辑模型后再试跑。
    </a-alert>
    <a-space align="center" style="margin-bottom: 12px" :wrap="false">
      <a-upload :show-file-list="false" accept="image/*" @change="onTestFileChange">
        <a-button size="small" type="secondary">上传图片</a-button>
      </a-upload>
      <span v-if="testFile" style="font-size: 12px; color: var(--ink-2)">
        已选：{{ testFile.name }}
        <a-button size="mini" type="text" status="danger" @click="clearTestFile">移除</a-button>
      </span>
      <span v-else style="font-size: 12px; color: var(--ink-3)">或</span>
      <a-input
        v-model="testInspirationId"
        placeholder="输入素材 ID 或完整 UUID"
        style="width: 260px"
        size="small"
        :disabled="!!testFile"
      />
      <a-button
        type="primary"
        size="small"
        @click="testAnalyze"
        :loading="testLoading"
        :disabled="!testInspirationId.trim() && !testFile"
      >
        {{ testLoading ? '分析中...' : '开始测试' }}
      </a-button>
    </a-space>
    <a-textarea
      v-model="testCustomPrompt"
      :auto-size="{ minRows: 2, maxRows: 6 }"
      placeholder="可选：临时覆盖 Prompt（仅本次试跑；留空则使用该模型已保存的 Prompt）"
      size="small"
      style="font-family: monospace; font-size: 12px; margin-bottom: 12px"
    />
    <div v-if="testRawResponse || testLoading" style="margin-top: 8px">
      <a-alert v-if="testModel" type="success" style="margin-bottom: 8px">
        <template #title
          >测试完成 — 模型: {{ testModel }} · 耗时: {{ formatMs(testElapsedMs) }}</template
        >
      </a-alert>
      <a-collapse>
        <a-collapse-item header="解析结果">
          <div v-if="testParsed && Object.keys(testParsed).length">
            <div v-for="(val, key) in testParsed" :key="key" style="margin-bottom: 6px">
              <a-tag color="arcoblue" size="small" style="margin-right: 4px">{{ key }}</a-tag>
              <span style="font-size: 12px; word-break: break-all">{{ JSON.stringify(val) }}</span>
            </div>
          </div>
          <a-empty v-else description="未能解析出结构化结果" />
        </a-collapse-item>
        <a-collapse-item header="原始响应">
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
            >{{ testRawResponse }}</pre>
        </a-collapse-item>
      </a-collapse>
    </div>
  </a-card>
</template>
