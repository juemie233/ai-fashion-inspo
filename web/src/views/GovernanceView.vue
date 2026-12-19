<script setup lang="ts">
/** 数据治理页：批量清理、数据完整性、重复文件、近似重复（素材管理的治理类功能拆分）。 */

import { ref, onMounted, onUnmounted, watch } from 'vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { useRouter, useRoute } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import {
  cleanupOrphanFiles,
  fetchAdminStats,
  fetchDuplicateGroups,
  fetchIntegrityCheck,
  fetchLargestFiles,
  startDeduplicate,
  submitBatchDelete as submitBatchDeleteApi,
} from '@/api/admin'
import { API_DEEP_VERIFY_TIMEOUT_MS, API_SCAN_TIMEOUT_MS } from '@/constants/api'
import { formatSize } from '@/utils/format'
import { useAdminTask } from '@/composables/useAdminTask'
import type {
  Stats,
  LargeFile,
  MissingFile,
  OrphanFile,
  SizeMismatchFile,
  HashMismatchFile,
  DuplicateGroup,
  DedupResult,
} from '@/types/admin'

import AdminTaskProgress from '@/components/admin/AdminTaskProgress.vue'
import AdminProblemCards from '@/components/admin/AdminProblemCards.vue'
import AdminIntegrityCheck from '@/components/admin/AdminIntegrityCheck.vue'
import AdminDuplicates from '@/components/admin/AdminDuplicates.vue'
import AdminNearDuplicates from '@/components/admin/AdminNearDuplicates.vue'
import FolderTagMappingPanel from '@/components/admin/FolderTagMappingPanel.vue'

const router = useRouter()
const route = useRoute()

// ── 子页面（小菜单）状态：URL 持久化，刷新后停留在原小页面 ──
type GovernanceTab = 'cleanup' | 'integrity' | 'duplicates' | 'neardup' | 'folderTags'
const GOVERNANCE_TABS: GovernanceTab[] = [
  'cleanup',
  'integrity',
  'duplicates',
  'neardup',
  'folderTags',
]

function initialTab(): GovernanceTab {
  const t = route.query.tab
  return t && GOVERNANCE_TABS.includes(t as GovernanceTab) ? (t as GovernanceTab) : 'cleanup'
}
const activeTab = ref<GovernanceTab>(initialTab())

watch(activeTab, (tab) => {
  const query = { ...route.query }
  if (tab === 'cleanup') {
    delete query.tab
  } else {
    query.tab = tab
  }
  router.replace({ query })
  // 完整性巡检是懒加载的：第一次进入该 Tab 时扫一次，之后来回切换不重复扫描
  loadIntegrityIfNeeded(tab)
})

// ── 响应式状态 ──

const stats = ref<Stats | null>(null)
const largestFiles = ref<LargeFile[]>([])
const missingFiles = ref<MissingFile[]>([])
const orphanFiles = ref<OrphanFile[]>([])
const orphanSize = ref(0)
const sizeMismatches = ref<SizeMismatchFile[]>([])
const hashMismatches = ref<HashMismatchFile[]>([])
const integrityScanner = ref('')
const integrityVerifyHash = ref(false)
const deepChecking = ref(false)
const duplicates = ref<DuplicateGroup[]>([])
const dupCount = ref(0)
const dupSize = ref(0)
/** 首屏两块数据独立加载：大库下 /admin/stats 可能很慢，不能拖住其它块 */
const statsLoading = ref(true)
const largestLoading = ref(true)
const statsError = ref(false)
const largestError = ref(false)
const checking = ref(false)

// ── 批量删除 / 去重 ──
const clearingUntagged = ref(false)
const clearingFailed = ref(false)
const deduplicating = ref(false)
const dedupResult = ref<DedupResult | null>(null)

// ── 后台任务轮询（批量删除/去重）──
const { adminTask, startAdminPolling, stopAdminPolling, resumeAdminTask } = useAdminTask()

/** 后台任务完成后的统一处理：根据任务类型刷新统计并提示 */
function handleAdminTaskDone() {
  const task = adminTask.value
  const r = task?.result
  if (task?.type === 'deduplicate') {
    dedupResult.value = r
      ? {
          groups_processed: r.groups_processed ?? 0,
          files_deleted: r.files_deleted ?? 0,
          freed_bytes: r.freed_bytes ?? 0,
        }
      : null
    if (!r || r.files_deleted === 0) {
      Message.info('未找到可删除的重复文件')
    } else {
      Message.success(
        `去重完成：处理 ${r.groups_processed ?? 0} 组，删除 ${r.files_deleted ?? 0} 个冗余文件，释放 ${formatSize(r.freed_bytes ?? 0)} 空间`,
      )
    }
    loadDuplicates()
  } else {
    const label =
      r?.label === 'untagged'
        ? '无标签素材'
        : r?.label === 'analysis_failed'
          ? '分析失败素材'
          : '素材'
    const deleted = r?.deleted_count ?? 0
    if (deleted === 0 && (task?.total ?? 0) > 0) {
      // 提交的 ID 已不在库里（多为列表陈旧时的重复提交）：如实说明，别显示
      // 「已删除 0 个素材」让人以为删除没生效
      Message.warning('这批素材已不在库中（可能已被删除过），本次没有删除任何记录')
    } else {
      Message.success(`已删除 ${deleted} 个${label}，释放 ${formatSize(r?.freed_bytes ?? 0)} 空间`)
    }
  }
  adminTask.value = null
  loadAll()
}

// ── 数据加载 ──
//
// /admin/stats 与 /admin/largest-files 各自独立 loading/失败：真实大库 stats 慢时，
// largest-files 仍能先展示；任一失败也只影响自己那块，不会因为 Promise.all 整块失败
// 把另一边的成功数据一起丢掉。

/** 加载顶部统计（慢接口，独立错误） */
async function loadStats(): Promise<void> {
  statsLoading.value = true
  statsError.value = false
  try {
    stats.value = await fetchAdminStats()
  } catch {
    statsError.value = true
    Message.error('加载统计数据失败')
  } finally {
    statsLoading.value = false
  }
}

/** 加载最大文件列表（与 stats 并行、互不阻塞） */
async function loadLargestFiles(): Promise<void> {
  largestLoading.value = true
  largestError.value = false
  try {
    largestFiles.value = await fetchLargestFiles()
  } catch {
    largestError.value = true
    Message.error('加载最大文件失败')
  } finally {
    largestLoading.value = false
  }
}

/** 首屏/任务完成后刷新两块数据（并行但各自独立收尾） */
async function loadAll() {
  await Promise.all([loadStats(), loadLargestFiles()])
}

/** 完整性巡检结果是否已加载过：懒加载去重，避免来回切 Tab 重复扫描全库 */
let integrityLoaded = false

async function loadIntegrity(force = false, verifyHash = false) {
  if (verifyHash) deepChecking.value = true
  else checking.value = true
  try {
    // 首次/懒加载走普通请求（后端可走缓存）；手动「重新检查」才 force 全扫；
    // 深度校验（verify_hash=true）不走缓存且需读全库文件，单独放宽超时。
    let data: {
      missing_files: MissingFile[]
      orphan_files: OrphanFile[]
      orphan_total_size_bytes: number
      size_mismatches?: SizeMismatchFile[]
      hash_mismatches?: HashMismatchFile[]
      verify_hash: boolean
      scanner?: string
    }
    if (verifyHash) {
      data = await fetchIntegrityCheck({
        verifyHash: true,
        timeout: API_DEEP_VERIFY_TIMEOUT_MS,
      })
    } else {
      data = await fetchIntegrityCheck({ force })
    }
    missingFiles.value = data.missing_files
    orphanFiles.value = data.orphan_files
    orphanSize.value = data.orphan_total_size_bytes
    sizeMismatches.value = data.size_mismatches ?? []
    hashMismatches.value = data.hash_mismatches ?? []
    integrityVerifyHash.value = Boolean(data.verify_hash)
    integrityScanner.value = data.scanner || 'python'
    integrityLoaded = true
  } catch {
    Message.error(verifyHash ? '深度校验失败' : '完整性检查失败')
  } finally {
    if (verifyHash) deepChecking.value = false
    else checking.value = false
  }
}

/** 手动「重新检查」：强制后端重新扫描（首次进入 Tab 不强制） */
function recheckIntegrity() {
  void loadIntegrity(true)
}

/** 深度校验：比对全库文件大小与 SHA-256（耗时较长，由卡片二次确认后发起） */
function verifyIntegrityHash() {
  void loadIntegrity(false, true)
}

/** 进入「数据完整性」Tab 时懒加载一次巡检（挂载时初始 Tab 就是 integrity 也触发） */
function loadIntegrityIfNeeded(tab: GovernanceTab) {
  if (tab === 'integrity' && !integrityLoaded) loadIntegrity()
}

async function loadDuplicates() {
  checking.value = true
  try {
    // 后端路由是 /admin/find-duplicates（/admin/duplicates 会 404）。
    // 同时放宽超时：全库重复扫描属于长请求，不能沿用 30 秒全局上限。
    const data = await fetchDuplicateGroups<{
      duplicate_groups: DuplicateGroup[]
      duplicate_count: number
      wasted_bytes: number
    }>(API_SCAN_TIMEOUT_MS)
    duplicates.value = data.duplicate_groups
    dupCount.value = data.duplicate_count
    dupSize.value = data.wasted_bytes
  } catch (e) {
    Message.error(getApiErrorMessage(e, '重复检测失败'))
  } finally {
    checking.value = false
  }
}

/** 手动检测重复：先清掉上次的去重结果提示，再加载重复列表 */
function scanDuplicates() {
  dedupResult.value = null
  loadDuplicates()
}

// ── 去重删除 ──

async function deduplicate() {
  deduplicating.value = true
  dedupResult.value = null
  try {
    const data = await startDeduplicate<{ message: string; task_id: number }>()
    adminTask.value = {
      id: data.task_id,
      type: 'deduplicate',
      status: 'pending',
      progress: 0,
      total: 0,
      done: 0,
      result: null,
      error: null,
    }
    Message.success(data.message)
    startAdminPolling(data.task_id, () => handleAdminTaskDone())
  } catch (e) {
    Message.error(getApiErrorMessage(e, '去重删除失败'))
  } finally {
    deduplicating.value = false
  }
}

// ── 清理孤立文件 ──

async function cleanOrphans() {
  try {
    const data = await cleanupOrphanFiles<{ deleted_count: number; freed_bytes: number }>()
    Message.success(
      `已删除 ${data.deleted_count} 个孤立文件，释放 ${formatSize(data.freed_bytes)} 空间`,
    )
    await loadIntegrity()
    await loadAll() // 顶部统计（存储总大小/来源分布）同步刷新
  } catch {
    Message.error('清理失败')
  }
}

// ── 批量删除（异步任务）──

/** 提交批量删除任务（按条件或按 ID 列表）并开启进度轮询 */
async function submitBatchDelete(payload: { ids?: string[]; condition?: string }) {
  const data = await submitBatchDeleteApi<{ message: string; task_id: number }>(payload)
  adminTask.value = {
    id: data.task_id,
    type: 'batch_delete',
    status: 'pending',
    progress: 0,
    total: 0,
    done: 0,
    result: null,
    error: null,
  }
  Message.success(data.message)
  startAdminPolling(data.task_id, () => handleAdminTaskDone())
}

/** 按条件批量删除（无标签 / 分析失败） */
async function batchDeleteByCondition(condition: string) {
  try {
    if (condition === 'untagged') clearingUntagged.value = true
    else clearingFailed.value = true
    await submitBatchDelete({ condition })
  } catch {
    Message.error('批量删除失败')
  } finally {
    clearingUntagged.value = false
    clearingFailed.value = false
  }
}

/** 近似重复页：勾选素材执行物理删除（冗余文件直接释放空间，不走垃圾桶；复用批量删除任务 + 审计留痕） */
async function handleNearDuplicateDelete(ids: string[], done?: (ok: boolean) => void) {
  try {
    await submitBatchDelete({ ids })
    done?.(true)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '删除失败'))
    done?.(false)
  }
}

/** 近似重复页「删除两张」：子组件已提交批量删除任务，接管进度轮询（任务完成后刷新统计） */
function handleTaskStarted(taskId: number, msg: string) {
  adminTask.value = {
    id: taskId,
    type: 'batch_delete',
    status: 'pending',
    progress: 0,
    total: 0,
    done: 0,
    result: null,
    error: null,
  }
  Message.success(msg)
  startAdminPolling(taskId, () => handleAdminTaskDone())
}

// ── 生命周期 ──

onMounted(() => {
  loadAll()
  resumeAdminTask(() => handleAdminTaskDone())
  // 初始 URL 就停在「数据完整性」时（如刷新/分享链接）立即巡检，否则等用户切过去
  loadIntegrityIfNeeded(activeTab.value)
})

onUnmounted(() => {
  stopAdminPolling()
})
</script>

<template>
  <div class="governance-page">
    <h2 class="page-title">数据治理</h2>
    <p class="subtitle">批量清理、完整性检查与去重维护</p>

    <!-- ====== 后台任务进度（全局） ====== -->
    <admin-task-progress :task="adminTask" />

    <!-- ====== 子页面小菜单 ====== -->
    <a-tabs v-model:active-key="activeTab" type="line" lazy-load>
      <!-- 批量清理 -->
      <a-tab-pane key="cleanup" title="批量清理">
        <admin-problem-cards
          :stats="stats"
          :clearing-untagged="clearingUntagged"
          :clearing-failed="clearingFailed"
          @delete-untagged="batchDeleteByCondition('untagged')"
          @delete-failed="batchDeleteByCondition('analysis_failed')"
        />
        <p style="color: var(--ink-3); font-size: 12px">
          提示：清理无标签或分析失败的素材可回收空间；删除前请确认这些素材确实不再需要。
        </p>
      </a-tab-pane>

      <!-- 数据完整性 -->
      <a-tab-pane key="integrity" title="数据完整性">
        <admin-integrity-check
          :missing-files="missingFiles"
          :orphan-files="orphanFiles"
          :orphan-bytes="orphanSize"
          :checking="checking"
          :scanner="integrityScanner"
          :size-mismatches="sizeMismatches"
          :hash-mismatches="hashMismatches"
          :verifying="deepChecking"
          :verify-hash="integrityVerifyHash"
          @recheck="recheckIntegrity"
          @clean-orphans="cleanOrphans"
          @verify-hash="verifyIntegrityHash"
        />
      </a-tab-pane>

      <!-- 重复文件 -->
      <a-tab-pane key="duplicates" title="重复文件">
        <admin-duplicates
          :duplicates="duplicates"
          :dup-count="dupCount"
          :dup-bytes="dupSize"
          :checking="checking"
          :deduplicating="deduplicating"
          :dedup-result="dedupResult"
          @scan="scanDuplicates"
          @deduplicate="deduplicate"
        />
      </a-tab-pane>

      <!-- 近似重复（感知哈希） -->
      <a-tab-pane key="neardup" title="近似重复">
        <admin-near-duplicates
          @delete-selected="handleNearDuplicateDelete"
          @task-started="handleTaskStarted"
        />
      </a-tab-pane>

      <!-- 抖音收藏夹 → 穿搭大标签映射 -->
      <a-tab-pane key="folderTags" title="抖音收藏夹标签">
        <folder-tag-mapping-panel />
      </a-tab-pane>
    </a-tabs>
  </div>
</template>

<style scoped>
.governance-page {
  max-width: 1100px;
  margin: 0 auto;
}
.subtitle {
  color: var(--ink-3);
  margin-bottom: 24px;
}

.governance-page {
  max-width: 1400px;
  padding-bottom: 32px;
}

.subtitle {
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.8;
  margin: 0 0 20px;
  max-width: 52em;
}
</style>
