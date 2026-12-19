<script setup lang="ts">
/** 采集管理页：采集任务创建、日志查看、结果预览、源配置。 */

import { h, reactive, ref, watch, onMounted, onUnmounted } from 'vue'
import { Button, Popconfirm } from '@arco-design/web-vue'
import { renderTimeCell } from '@/utils/format'
import { useScraperTasks } from '@/composables/useScraperTasks'
import { useScraperLog } from '@/composables/useScraperLog'
import { useScraperFunnel } from '@/composables/useScraperFunnel'
import { useScraperResults } from '@/composables/useScraperResults'
import { useScraperConfig } from '@/composables/useScraperConfig'
import { usePageTitle } from '@/composables/usePageTitle'
import ScraperTaskForm from '@/components/scraper/ScraperTaskForm.vue'
import ScraperTaskTable from '@/components/scraper/ScraperTaskTable.vue'
import ScraperLogViewer from '@/components/scraper/ScraperLogViewer.vue'
import ScraperFunnelModal from '@/components/scraper/ScraperFunnelModal.vue'
import ScraperResultsPanel from '@/components/scraper/ScraperResultsPanel.vue'
import ScraperConfigTab from '@/components/scraper/ScraperConfigTab.vue'
import ScraperScheduleTab from '@/components/scraper/ScraperScheduleTab.vue'
import ScraperStatsPanel from '@/components/scraper/ScraperStatsPanel.vue'
import ScraperRoiPanel from '@/components/scraper/ScraperRoiPanel.vue'
import F2ImportCard from '@/components/scraper/F2ImportCard.vue'
import F2LikeCard from '@/components/scraper/F2LikeCard.vue'
import F2TaskHistory from '@/components/scraper/F2TaskHistory.vue'
import SpiderXhsCard from '@/components/scraper/SpiderXhsCard.vue'
import SpiderXhsTaskHistory from '@/components/scraper/SpiderXhsTaskHistory.vue'
import StatusTag from '@/components/common/StatusTag.vue'
import type { ScraperTask } from '@/types/scraper'

/** 当前激活的页签：tasks 采集任务 / config 源配置 / schedules 定时采集 */
const activeTab = ref<'tasks' | 'config' | 'schedules'>(
  (localStorage.getItem('scraper-active-tab') as 'tasks' | 'config' | 'schedules') || 'tasks',
)

/** 采集任务页签内的通道：f2 抖音 / spider 小红书 / cdp 浏览器 */
type ScraperChannel = 'f2' | 'spider' | 'cdp'

const CHANNEL_KEYS: ScraperChannel[] = ['f2', 'spider', 'cdp']
const CHANNEL_META: Record<ScraperChannel, { label: string; desc: string }> = {
  f2: { label: '抖音 · f2 通道', desc: '增量下载已登记博主作品，或归档我的喜欢 / 收藏' },
  spider: { label: '小红书 · Spider_XHS', desc: '外部桥接采集笔记、关键词、博主主页与评论' },
  cdp: {
    label: 'CDP 浏览器通道',
    desc: '真实 Chrome 搜索关键词或博主主页，提取图集 / 视频 / 正文',
  },
}

function readActiveChannel(): ScraperChannel {
  const saved = localStorage.getItem('scraper-active-channel')
  return CHANNEL_KEYS.includes(saved as ScraperChannel) ? (saved as ScraperChannel) : 'f2'
}

/** 当前激活的采集通道（持久化到 localStorage） */
const activeChannel = ref<ScraperChannel>(readActiveChannel())

/**
 * 已访问过的通道：首次切入时才挂载，之后用 v-show 保持挂载。
 * 避免切走再切回时销毁表单输入/弹窗状态，以及重复请求组件初始化接口。
 */
const visitedChannels = reactive(new Set<ScraperChannel>([activeChannel.value]))

watch(activeChannel, (v) => {
  localStorage.setItem('scraper-active-channel', v)
  visitedChannels.add(v)
})

/** 页签中文标签（浏览器标题用；与模板里的 title 保持一致） */
const TAB_LABELS: Record<'tasks' | 'config' | 'schedules', string> = {
  tasks: '采集任务',
  config: '源配置',
  schedules: '定时采集',
}

// 本页页签存在 localStorage 而非 URL，路由守卫读不到，故由视图自己维护标题
usePageTitle(() => `采集管理-${TAB_LABELS[activeTab.value]}`)

/** 抖音采集历史组件引用：两条 f2 入口提交任务后立刻刷新历史（否则要等 WS 首个事件） */
const f2History = ref<InstanceType<typeof F2TaskHistory> | null>(null)
/** 小红书 Spider_XHS 采集历史：提交任务后刷新，避免等 WS 首个事件 */
const spiderHistory = ref<InstanceType<typeof SpiderXhsTaskHistory> | null>(null)

// ===== 各业务域 composable =====
const {
  sources,
  tasks,
  tombstoneCount,
  cookieStatuses,
  defaultMaxCount,
  taskFilterPlatform,
  taskFilterStatus,
  taskSort,
  taskPage,
  taskPageSize,
  taskTotal,
  deletingTask,
  clearing,
  retrying,
  retryingTask,
  copyingTask,
  taskStats,
  hasFailedTasks,
  loadAll,
  refreshTasks,
  onFilterChange,
  onPageChange,
  cancelTask,
  deleteSingleTask,
  clearAllTasks,
  retryFailedTasks,
  retrySingleTask,
  copyTask,
  startPollIfNeeded,
  stopPoll,
  copyText,
  platformName,
  formatDate,
  parseKeywords,
  getTaskDuration,
} = useScraperTasks()

const { logTaskId, logContent, logLoading, viewLog, closeLog } = useScraperLog()

const { funnelTaskId, funnelData, funnelOpen, viewFunnel } = useScraperFunnel()

const {
  resultsTaskId,
  resultsItems,
  resultsTotal,
  resultsLoading,
  selectedIds,
  deletingResults,
  viewResults,
  loadMoreResults,
  toggleSelect,
  selectAll,
  deleteSelected,
} = useScraperResults({ refreshTasks })

const {
  showTombstone,
  showingCookieImport,
  cookiePlatform,
  cookieJsonInput,
  deletingCookie,
  verifyingCookie,
  importCookie,
  deleteCookie,
  verifyCookie,
} = useScraperConfig()

/** 点击 Cookie 导入：执行导入，成功则刷新全量数据（来源/任务/Cookie 状态） */
async function onCookieImport() {
  const ok = await importCookie()
  if (ok) loadAll()
}

/** 点击 Cookie 删除：执行删除，成功则刷新 Cookie 状态 */
async function onDeleteCookie(platform: string) {
  const ok = await deleteCookie(platform)
  if (ok) loadAll()
}

/** 点击 Cookie 校验：执行真实登录态校验，刷新 Cookie 状态（展示校验徽标） */
async function onVerifyCookie(platform: string) {
  const state = await verifyCookie(platform)
  if (state !== null) loadAll()
}

// 页签切换：持久化选择；切回任务页签时刷新（定时计划「立即执行」可能在别的页签新建了任务）
watch(activeTab, (v) => {
  localStorage.setItem('scraper-active-tab', v)
  if (v === 'tasks') {
    refreshTasks()
    startPollIfNeeded()
  }
})

/** 任务创建成功后：刷新列表并启动轮询 */
function onTaskCreated() {
  refreshTasks()
  startPollIfNeeded()
}

// ── 表格列 ──
// 注意：必须用函数而非 computed，否则 render 闭包里的 ref 变化不会触发表格重渲染，
// 导致「结果/日志/漏斗」按钮文本与删除 loading 态不更新。
function getTableColumns() {
  return [
    {
      title: '平台',
      key: 'platform',
      width: 80,
      render: ({ record }: { record: ScraperTask }) => platformName(record.platform),
    },
    {
      title: '关键词',
      key: 'config',
      width: 160,
      ellipsis: { tooltip: true },
      render: ({ record }: { record: ScraperTask }) => parseKeywords(record.config),
    },
    {
      title: '状态',
      key: 'status',
      width: 80,
      render: ({ record }: { record: ScraperTask }) => h(StatusTag, { status: record.status }),
    },
    { title: '发现', dataIndex: 'items_found', width: 55 },
    { title: '新增', dataIndex: 'items_added', width: 55 },
    {
      title: '耗时',
      key: 'duration',
      width: 70,
      render: ({ record }: { record: ScraperTask }) => getTaskDuration(record),
    },
    {
      title: '错误',
      key: 'error',
      width: 140,
      ellipsis: { tooltip: true },
      render: ({ record }: { record: ScraperTask }) =>
        record.error
          ? h(
              'span',
              {
                style: {
                  color: 'var(--seal)',
                  cursor: 'pointer',
                  textDecoration: 'underline',
                  fontSize: '12px',
                },
                title: record.error,
                onClick: () => copyText(record.error!),
              },
              record.error.length > 25 ? record.error.slice(0, 25) + '…' : record.error,
            )
          : '-',
    },
    {
      title: '时间',
      key: 'created_at',
      width: 150,
      render: ({ record }: { record: ScraperTask }) =>
        renderTimeCell(formatDate(record.created_at)),
    },
    {
      title: '操作',
      key: 'actions',
      width: 250,
      render: ({ record }: { record: ScraperTask }) => {
        const r = record
        const btns: any[] = []
        if (r.items_added > 0)
          btns.push(
            h(
              Button,
              {
                size: 'mini',
                type: 'primary',
                status: resultsTaskId.value === r.id ? 'warning' : undefined,
                onClick: () => viewResults(r.id),
              },
              () => (resultsTaskId.value === r.id ? '收起' : '结果'),
            ),
          )
        btns.push(
          h(Button, { size: 'mini', onClick: () => viewLog(r.id) }, () =>
            logTaskId.value === r.id ? '关闭日志' : '日志',
          ),
        )
        if (r.diagnostics)
          btns.push(
            h(
              Button,
              {
                size: 'mini',
                type: 'secondary',
                status: funnelTaskId.value === r.id ? 'warning' : undefined,
                onClick: () => viewFunnel(r),
              },
              () => (funnelTaskId.value === r.id ? '关闭漏斗' : '漏斗'),
            ),
          )
        if (r.status === 'pending' || r.status === 'running')
          btns.push(
            h(
              Button,
              { size: 'mini', type: 'outline', status: 'warning', onClick: () => cancelTask(r.id) },
              () => '取消',
            ),
          )
        if (r.status === 'failed')
          btns.push(
            h(
              Button,
              {
                size: 'mini',
                type: 'outline',
                status: 'warning',
                loading: retryingTask.value === r.id,
                onClick: () => retrySingleTask(r.id),
              },
              () => '续采',
            ),
          )
        btns.push(
          h(
            Button,
            {
              size: 'mini',
              type: 'outline',
              loading: copyingTask.value === r.id,
              onClick: () => copyTask(r),
            },
            () => '复制',
          ),
        )
        btns.push(
          h(
            Popconfirm,
            { content: '确定删除此记录？', onOk: () => deleteSingleTask(r.id) },
            {
              default: () =>
                h(
                  Button,
                  {
                    size: 'mini',
                    type: 'outline',
                    status: 'danger',
                    loading: deletingTask.value === r.id,
                  },
                  () => '删除',
                ),
            },
          ),
        )
        return h('span', { style: { display: 'flex', gap: '4px', flexWrap: 'wrap' } }, btns)
      },
    },
  ]
}

function expandedRowRender(row: ScraperTask) {
  let configText = ''
  if (row.config) {
    try {
      configText = JSON.stringify(JSON.parse(row.config), null, 2)
    } catch {
      configText = row.config // 历史脏数据无法解析时展示原文
    }
  }
  return h('div', { style: { padding: '12px 24px', maxWidth: '700px' } }, [
    configText
      ? h('div', { style: { marginBottom: '8px' } }, [
          h('span', { style: { color: 'var(--ink-3)', fontSize: '12px' } }, '配置：'),
          h(
            'pre',
            { style: { margin: '4px 0', fontSize: '12px', whiteSpace: 'pre-wrap' } },
            configText,
          ),
        ])
      : null,
    row.error
      ? h('div', [
          h('span', { style: { color: 'var(--seal)', fontSize: '12px' } }, '错误：'),
          h(
            'pre',
            {
              style: {
                margin: '4px 0',
                fontSize: '12px',
                color: 'var(--seal)',
                whiteSpace: 'pre-wrap',
                background: 'var(--seal-soft)',
                padding: '8px',
                borderRadius: '4px',
              },
            },
            row.error,
          ),
        ])
      : null,
  ])
}

onMounted(() => {
  loadAll()
  startPollIfNeeded()
})
onUnmounted(() => {
  stopPoll()
})
</script>

<template>
  <div class="scraper-page">
    <h2 class="page-title">采集管理</h2>
    <p class="subtitle">自动化采集小红书和抖音的穿搭内容</p>

    <a-tabs v-model:active-key="activeTab" type="line">
      <!-- 采集任务 Tab：概览 + 按通道切换（抖音 f2 / 小红书 Spider_XHS / CDP 浏览器） -->
      <a-tab-pane key="tasks" title="采集任务">
        <div class="overview-block">
          <ScraperStatsPanel />
          <!-- 采集 ROI 漏斗：按关键词 / 博主看「采集量 → 入库量 → 合格率」 -->
          <ScraperRoiPanel />
        </div>

        <!-- 采集通道切换：各通道独立入口，避免所有表单纵向堆叠 -->
        <div class="channel-switch" role="tablist" aria-label="采集通道">
          <button
            v-for="key in CHANNEL_KEYS"
            :key="key"
            type="button"
            role="tab"
            class="channel-tab"
            :class="{ 'is-active': activeChannel === key }"
            :aria-selected="activeChannel === key"
            @click="activeChannel = key"
          >
            <span class="channel-tab-title">{{ CHANNEL_META[key].label }}</span>
            <span class="channel-tab-desc">{{ CHANNEL_META[key].desc }}</span>
          </button>
        </div>

        <div class="channel-panel">
          <!-- 通道 A：抖音 · f2（增量下载 + 我的喜欢 / 收藏） -->
          <div
            v-if="visitedChannels.has('f2')"
            v-show="activeChannel === 'f2'"
            class="channel-pane"
            data-channel="f2"
          >
            <!-- 一键获取素材（抖音 f2）：增量下载 → 去重入库 -->
            <F2ImportCard @submitted="f2History?.reload()" />

            <div class="f2-like-grid">
              <!-- 我的喜欢（点赞作品）：填自己的主页链接，全量翻页后按同一套判重入库 -->
              <F2LikeCard mode="like" @submitted="f2History?.reload()" />

              <!-- 我的收藏（抖音收藏列表）：同一套链路，入库后按抖音收藏夹归位到二级收藏夹 -->
              <F2LikeCard mode="collection" @submitted="f2History?.reload()" />
            </div>

            <!-- 抖音采集历史（f2 增量下载）：两条入口的任务都在这里，可展开结果审查 -->
            <F2TaskHistory ref="f2History" />
          </div>

          <!-- 通道 B：小红书 · Spider_XHS 外部桥接 -->
          <div
            v-if="visitedChannels.has('spider')"
            v-show="activeChannel === 'spider'"
            class="channel-pane"
            data-channel="spider"
          >
            <SpiderXhsCard @submitted="spiderHistory?.reload()" />
            <SpiderXhsTaskHistory ref="spiderHistory" />
          </div>

          <!-- 通道 C：CDP 浏览器通道（小红书 / 抖音搜索、博主页） -->
          <div
            v-if="visitedChannels.has('cdp')"
            v-show="activeChannel === 'cdp'"
            class="channel-pane"
            data-channel="cdp"
          >
            <ScraperTaskForm :default-max-count="defaultMaxCount" @created="onTaskCreated" />

            <ScraperTaskTable
              :tasks="tasks"
              :columns="getTableColumns()"
              :expanded-row-render="expandedRowRender"
              :stats="taskStats"
              :has-failed="hasFailedTasks"
              :retrying="retrying"
              :clearing="clearing"
              v-model:filter-platform="taskFilterPlatform"
              v-model:filter-status="taskFilterStatus"
              v-model:sort="taskSort"
              :page="taskPage"
              :page-size="taskPageSize"
              :total="taskTotal"
              @filter-change="onFilterChange"
              @sort-change="onFilterChange"
              @page-change="onPageChange"
              @retry-failed="retryFailedTasks"
              @clear-all="clearAllTasks"
            >
              <template #extra>
                <!-- 日志查看器 -->
                <ScraperLogViewer
                  v-if="logTaskId !== null"
                  :task-id="logTaskId"
                  :content="logContent"
                  :loading="logLoading"
                  @close="closeLog"
                />

                <!-- 漏斗视图弹窗 -->
                <ScraperFunnelModal
                  v-model:show="funnelOpen"
                  :task-id="funnelTaskId"
                  :data="funnelData"
                />

                <!-- 结果预览 -->
                <ScraperResultsPanel
                  v-if="resultsTaskId !== null"
                  :items="resultsItems"
                  :total="resultsTotal"
                  :loading="resultsLoading"
                  :selected-ids="selectedIds"
                  :deleting="deletingResults"
                  @select-all="selectAll"
                  @load-more="loadMoreResults"
                  @toggle-select="toggleSelect"
                  @delete-selected="deleteSelected"
                />
              </template>
            </ScraperTaskTable>
          </div>
        </div>
      </a-tab-pane>

      <!-- 源配置 Tab -->
      <a-tab-pane key="config" title="源配置">
        <ScraperConfigTab
          :sources="sources"
          :tombstone-count="tombstoneCount"
          :cookie-statuses="cookieStatuses"
          :deleting-cookie="deletingCookie"
          :verifying-cookie="verifyingCookie"
          v-model:show-tombstone="showTombstone"
          v-model:show-cookie-import="showingCookieImport"
          v-model:cookie-platform="cookiePlatform"
          v-model:cookie-json-input="cookieJsonInput"
          @import-cookie="onCookieImport"
          @delete-cookie="onDeleteCookie"
          @verify-cookie="onVerifyCookie"
          @cookie-refreshed="loadAll"
        />
      </a-tab-pane>

      <!-- 定时采集 Tab -->
      <a-tab-pane key="schedules" title="定时采集">
        <ScraperScheduleTab v-if="activeTab === 'schedules'" />
      </a-tab-pane>
    </a-tabs>
  </div>
</template>

<style scoped>
.scraper-page {
  max-width: 1400px;
  margin: 0 auto;
  padding-bottom: 32px;
}
.subtitle {
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.8;
  margin: 0 0 20px;
  max-width: 52em;
}
.overview-block {
  margin-bottom: 4px;
}
/* 采集通道切换：卡片式分段选择，替代原来纵向堆叠的分区标题 */
.channel-switch {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin: 4px 0 16px;
}
.channel-tab {
  flex: 1;
  min-width: 210px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 14px;
  text-align: left;
  cursor: pointer;
  font-family: inherit;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--sheet);
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.channel-tab:hover {
  border-color: var(--pine);
}
.channel-tab.is-active {
  border-color: var(--pine);
  background: var(--pine-soft);
  box-shadow: inset 0 0 0 1px var(--pine);
}
.channel-tab:focus-visible {
  outline: 2px solid var(--pine);
  outline-offset: 2px;
}
.channel-tab-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}
.channel-tab-desc {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-3);
}
.channel-panel {
  min-height: 120px;
}
/* 我的喜欢 / 收藏并排布局（窄屏自动回落单列） */
.f2-like-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 16px;
  align-items: start;
}
.f2-like-grid > :deep(.arco-card) {
  margin-bottom: 0 !important;
}
@media (max-width: 1000px) {
  .f2-like-grid {
    grid-template-columns: 1fr;
  }
}
</style>
