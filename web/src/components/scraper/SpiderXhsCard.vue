<script setup lang="ts">
/**
 * Spider_XHS 外部采集通道卡片。
 *
 * 检查外部仓库/独立 Python 环境是否就绪，提供六种采集模式表单并创建
 * `spider_xhs_fetch` 异步任务；任务进度与结果在任务中心查看。
 */

import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { fetchSpiderXhsStatus, startSpiderXhsFetch } from '@/api/scraper'
import { getApiErrorMessage } from '@/utils/apiError'
import XhsCookieRefresh from '@/components/scraper/XhsCookieRefresh.vue'
import type { SpiderXhsFetchResponse, SpiderXhsMode, SpiderXhsStatus } from '@/types/scraper'

interface ModeMeta {
  label: string
  hint: string
  placeholder: string
}

const MODE_META: Record<SpiderXhsMode, ModeMeta> = {
  search: {
    label: '关键词搜索',
    hint: '按关键词搜索笔记，可选排序与笔记类型。',
    placeholder: '输入关键词，例如：秋冬通勤穿搭',
  },
  note: {
    label: '单篇笔记',
    hint: '输入小红书笔记链接，采集图文/视频与正文。',
    placeholder: '粘贴笔记链接，如 https://www.xiaohongshu.com/explore/...',
  },
  user: {
    label: '博主主页',
    hint: '输入博主主页链接或 user_id，按「最多笔记」数量采集主页笔记。',
    placeholder: '粘贴博主主页链接，如 https://www.xiaohongshu.com/user/profile/...',
  },
  likes: {
    label: '我的喜欢',
    hint: '输入自己的主页链接或 user_id，按「最多笔记」数量采集「喜欢」列表笔记。',
    placeholder: '粘贴自己的主页链接或 user_id',
  },
  collects: {
    label: '我的收藏',
    hint: '输入自己的主页链接或 user_id，按「最多笔记」数量采集「收藏」列表笔记。',
    placeholder: '粘贴自己的主页链接或 user_id',
  },
  comments: {
    label: '笔记评论',
    hint: '输入单篇笔记链接，采集评论列表；任务结果保留前 50 条预览，完整列表保存于 manifest。',
    placeholder: '粘贴笔记链接',
  },
}

const MODE_OPTIONS = (Object.keys(MODE_META) as SpiderXhsMode[]).map((value) => ({
  value,
  label: MODE_META[value].label,
}))

const SORT_OPTIONS = [
  { value: 0, label: '综合' },
  { value: 1, label: '最新' },
  { value: 2, label: '最多点赞' },
  { value: 3, label: '最多评论' },
  { value: 4, label: '最多收藏' },
]

const NOTE_TYPE_OPTIONS = [
  { value: 0, label: '不限' },
  { value: 1, label: '视频' },
  { value: 2, label: '图文' },
]

const emit = defineEmits<{ (e: 'submitted', taskId: number): void }>()
const router = useRouter()

const status = ref<SpiderXhsStatus | null>(null)
const statusLoading = ref(false)
const statusError = ref('')
const submitting = ref(false)

const mode = ref<SpiderXhsMode>('search')
const query = ref('')
const url = ref('')
const limit = ref(20)
const sortType = ref(0)
const noteType = ref(0)

const lastTaskId = ref<number | null>(null)
const lastTaskMessage = ref('')

const isSearch = computed(() => mode.value === 'search')
const showLimit = computed(() => mode.value !== 'comments')
const currentMode = computed(() => MODE_META[mode.value])
const target = computed(() => (isSearch.value ? query.value.trim() : url.value.trim()))
const canSubmit = computed(
  () => Boolean(status.value?.available) && Boolean(target.value) && !submitting.value,
)
const statusLabel = computed(() => {
  if (status.value) return status.value.available ? '环境就绪' : '环境未就绪'
  return statusError.value ? '检测失败' : '检测中'
})
const statusColor = computed(() => {
  if (status.value) return status.value.available ? 'green' : 'orange'
  return statusError.value ? 'red' : 'gray'
})

async function loadStatus(silent = false): Promise<void> {
  statusLoading.value = true
  statusError.value = ''
  try {
    status.value = await fetchSpiderXhsStatus<SpiderXhsStatus>()
  } catch (e) {
    const message = getApiErrorMessage(e, '检测 Spider_XHS 环境失败')
    status.value = null
    statusError.value = message
    if (!silent) Message.error(message)
  } finally {
    statusLoading.value = false
  }
}

async function submit(): Promise<void> {
  if (!status.value?.available) {
    Message.warning('Spider_XHS 运行环境未就绪，请先修复环境后再试')
    return
  }
  if (isSearch.value && !query.value.trim()) {
    Message.warning('请输入搜索关键词')
    return
  }
  if (!isSearch.value && !url.value.trim()) {
    Message.warning(currentMode.value.hint)
    return
  }
  if (submitting.value) return

  const rawLimit = Number(limit.value)
  const safeLimit =
    limit.value == null || String(limit.value).trim() === '' || !Number.isFinite(rawLimit)
      ? 20
      : Math.min(200, Math.max(1, Math.round(rawLimit)))
  const payload: Record<string, unknown> = { mode: mode.value }
  if (showLimit.value) {
    payload.limit = safeLimit
  }
  if (isSearch.value) {
    payload.query = query.value.trim()
    payload.sort_type = sortType.value
    payload.note_type = noteType.value
  } else {
    payload.url = url.value.trim()
  }

  submitting.value = true
  try {
    const data = await startSpiderXhsFetch<SpiderXhsFetchResponse>(payload)
    lastTaskId.value = data.task_id
    lastTaskMessage.value = data.message || `已创建采集任务 #${data.task_id}`
    Message.success(lastTaskMessage.value)
    emit('submitted', data.task_id)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '创建 Spider_XHS 采集任务失败'))
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  void loadStatus()
})
</script>

<template>
  <a-card class="sxh-card" :bordered="false">
    <div class="sxh-head">
      <div class="sxh-head-main">
        <div class="sxh-title">
          Spider_XHS 通道
          <a-tag size="small" color="purple">实验性</a-tag>
        </div>
        <div class="sxh-sub">
          通过外部 Spider_XHS
          仓库采集小红书笔记：支持关键词搜索、单篇笔记、博主主页、喜欢、收藏与评论；媒体下载后自动去重入库。
        </div>
      </div>
      <a-space size="small">
        <a-tag size="small" :color="statusColor">{{ statusLabel }}</a-tag>
        <a-button size="mini" :loading="statusLoading" @click="loadStatus()">刷新状态</a-button>
      </a-space>
    </div>

    <div v-if="!status && !statusError" class="sxh-status">正在检测 Spider_XHS 运行环境…</div>
    <a-alert v-else-if="!status && statusError" type="warning" class="sxh-alert">
      {{ statusError }}
    </a-alert>
    <a-alert v-else-if="status && !status.available" type="warning" class="sxh-alert">
      <template #title>Spider_XHS 运行环境未就绪</template>
      <ul class="sxh-reasons">
        <li v-for="(reason, idx) in status.reasons" :key="idx">{{ reason }}</li>
      </ul>
      <div class="sxh-hint">
        按 docs/features/Spider_XHS接入实现说明.md 准备外部目录与独立 Python 环境，并在 backend/.env
        配置后重启后端。
      </div>
    </a-alert>
    <div v-else-if="status" class="sxh-status sxh-status--ok">
      <span class="sxh-dot"></span>
      <span>运行环境就绪：{{ status.python || status.dir }}</span>
    </div>
    <div v-if="status?.warnings?.length" class="sxh-warnings">
      {{ status.warnings.join('；') }}
    </div>

    <div class="sxh-cookie">
      <XhsCookieRefresh @refreshed="loadStatus(true)" />
    </div>

    <div class="sxh-form">
      <div class="sxh-field sxh-field--mode">
        <span class="sxh-label">采集模式</span>
        <a-select v-model="mode" :options="MODE_OPTIONS" size="small" class="sxh-mode-select" />
        <span class="sxh-hint">{{ currentMode.hint }}</span>
      </div>

      <div class="sxh-row">
        <div class="sxh-field sxh-field--grow">
          <span class="sxh-label">{{ isSearch ? '搜索关键词' : '目标链接' }}</span>
          <a-input
            v-if="isSearch"
            v-model="query"
            :max-length="200"
            allow-clear
            placeholder="输入关键词，例如：秋冬通勤穿搭"
            @press-enter="submit"
          />
          <a-input
            v-else
            v-model="url"
            :max-length="1000"
            allow-clear
            :placeholder="currentMode.placeholder"
            @press-enter="submit"
          />
        </div>
        <div v-if="showLimit" class="sxh-field sxh-field--limit">
          <span class="sxh-label">最多笔记</span>
          <a-input-number v-model="limit" :min="1" :max="200" :precision="0" />
        </div>
      </div>

      <div v-if="isSearch" class="sxh-row">
        <div class="sxh-field">
          <span class="sxh-label">排序</span>
          <a-select v-model="sortType" :options="SORT_OPTIONS" size="small" />
        </div>
        <div class="sxh-field">
          <span class="sxh-label">笔记类型</span>
          <a-select v-model="noteType" :options="NOTE_TYPE_OPTIONS" size="small" />
        </div>
      </div>

      <div class="sxh-actions">
        <a-button
          type="primary"
          size="small"
          :loading="submitting"
          :disabled="!canSubmit"
          @click="submit"
        >
          开始采集
        </a-button>
        <span class="sxh-hint">
          任务异步入队，由后台 worker 执行；可在任务中心查看进度与结果。
        </span>
      </div>
    </div>

    <div v-if="lastTaskId !== null" class="sxh-last">
      <span>{{ lastTaskMessage }}</span>
      <a-button type="text" size="mini" @click="router.push('/tasks')">去任务中心查看</a-button>
    </div>
  </a-card>
</template>

<style scoped>
.sxh-card {
  margin-bottom: 16px;
  background: linear-gradient(180deg, var(--sheet) 0%, var(--sheet) 100%);
  border: 1px solid var(--line);
}
.sxh-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.sxh-head-main {
  min-width: 0;
}
.sxh-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
}
.sxh-sub {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-3);
}
.sxh-status {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--ink-2);
}
.sxh-status--ok {
  color: var(--jade);
}
.sxh-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--jade);
  flex-shrink: 0;
}
.sxh-alert {
  margin-top: 10px;
}
.sxh-warnings {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--amber);
}
.sxh-reasons {
  margin: 4px 0 0;
  padding-left: 18px;
  line-height: 1.8;
}
.sxh-hint {
  font-size: 12px;
  color: var(--ink-3);
}
.sxh-cookie {
  margin-top: 8px;
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
}
.sxh-form {
  margin-top: 12px;
  padding: 12px;
  border-radius: var(--radius-md);
  background: var(--sheet-2);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.sxh-row {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
.sxh-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.sxh-field--mode {
  flex-direction: row;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.sxh-field--grow {
  flex: 1;
  min-width: 260px;
}
.sxh-field--limit :deep(.arco-input-number) {
  width: 120px;
}
.sxh-mode-select {
  width: 170px;
}
.sxh-label {
  font-size: 12px;
  color: var(--ink-2);
}
.sxh-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.sxh-last {
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  background: var(--pine-soft);
  font-size: 13px;
  color: var(--ink);
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
@media (max-width: 720px) {
  .sxh-head {
    flex-direction: column;
  }
}
</style>
