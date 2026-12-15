/** 人脸聚合分组域：未匹配人脸按疑似同一人聚类的任务、分组列表与整组指派。
 *
 * 为什么单独抽出：人脸页把「扫描/匹配/审核」与「聚合分组」两条链路写在一个
 * 1489 行的视图里，两边的状态、请求与轮询互不相干。这里把聚类这条链路整体
 * 搬出来（状态 + 请求 + 轮询 + 指派），视图只保留编排与模板。
 *
 * 唯一的跨域依赖是「整组指派后要刷新未匹配区」，由调用方以回调注入
 * （与 useAnalysisQueue / useF2Import 等 composable 的既有做法一致）。
 */

import { getCurrentScope, onScopeDispose, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  confirmFaceScan,
  fetchFaceClusterDetections,
  fetchFaceClusterGroups,
  fetchFaceClusterTask,
  runFaceCluster,
  type DetectionItem,
  type FaceClusterGroup,
  type FaceClusterGroups,
  type FaceScanTaskOut,
} from '@/api/faceScan'
import { getApiErrorMessage } from '@/utils/apiError'
import { pollTaskUntilIdle } from '@/utils/taskPollUntilIdle'
import { bloggersApi, modelsApi } from '@/api/persons'

export interface UseFaceClusterGroupsOptions {
  /** 整组指派成功后刷新未匹配人脸区（跨域回调） */
  loadUnmatched: () => void | Promise<void>
}

export function useFaceClusterGroups(options: UseFaceClusterGroupsOptions) {
  const clusterTask = ref<FaceScanTaskOut | null>(null)
  const clusterGroups = ref<FaceClusterGroup[]>([])
  const clusterTotal = ref(0)
  const clusterPage = ref(1)
  const clusterSummary = ref<FaceClusterGroups['summary']>(null)
  const clusterLoading = ref(false)
  const clustering = ref(false)
  // 展开的组：group_id → 明细分页状态
  const expandedGroupId = ref<number | null>(null)
  const groupDetailItems = ref<DetectionItem[]>([])
  const groupDetailTotal = ref(0)
  const groupDetailPage = ref(1)
  const groupDetailLoading = ref(false)
  const groupChecked = ref<Set<number>>(new Set())
  const groupActionBusy = ref(false)
  // 整组指派目标（复用未匹配区的人物选择器状态）
  const clusterAssignKind = ref<'blogger' | 'model'>('blogger')
  const clusterAssignPersonId = ref<number | undefined>(undefined)
  /** 聚类 tab 独立的人物选项：不能复用未匹配 tab 的列表（两者类型可不同） */
  const clusterAssignOptions = ref<Array<{ label: string; value: number }>>([])
  const clusterAssignLoading = ref(false)
  let groupsSeq = 0
  let groupDetailSeq = 0
  let clusterAssignOptionsSeq = 0
  let disposed = false
  if (getCurrentScope()) {
    onScopeDispose(() => {
      disposed = true
    })
  }

  /** 拉取最近聚类任务状态 */
  async function loadClusterTask() {
    try {
      const { cluster_task } = await fetchFaceClusterTask()
      clusterTask.value = cluster_task
    } catch {
      // 状态接口失败时不能把旧 running 永远留在页面上（busy 会永久为 true）
      clusterTask.value = null
    }
  }

  /** 加载聚类 tab 的人物候选（按当前 clusterAssignKind） */
  async function loadClusterAssignOptions() {
    const seq = ++clusterAssignOptionsSeq
    const requestKind = clusterAssignKind.value
    const api = requestKind === 'blogger' ? bloggersApi : modelsApi
    const isCurrent = () =>
      seq === clusterAssignOptionsSeq && clusterAssignKind.value === requestKind
    clusterAssignLoading.value = true
    // 候选开始加载即让旧类型下的已选人物失效：新候选返回前或加载失败时，
    // 都不能用旧 personId 配新 person_type 发起指派（成功后仍按原逻辑清空，语义一致）
    clusterAssignPersonId.value = undefined
    try {
      const all: Array<{ id: number; name: string }> = []
      let page = 1
      while (true) {
        const { items, total } = await api.fetchList({ page, size: 200, sort: 'name' })
        // 翻页途中切换了人物类型或发起了新加载：立即停止翻页，旧候选整体丢弃
        if (!isCurrent()) return
        all.push(...items)
        if (all.length >= total || items.length === 0) break
        page += 1
      }
      clusterAssignOptions.value = all.map((p) => ({ label: p.name, value: p.id }))
      clusterAssignPersonId.value = undefined
    } catch (e) {
      // 过期请求（已切到另一人物类型或已有新加载）不能弹旧错误、不能清空新候选
      if (!isCurrent()) return
      clusterAssignOptions.value = []
      Message.error(getApiErrorMessage(e, '加载人物候选失败'))
    } finally {
      // loading 只由最新请求复位；过期请求的 finally 不能提前结束还在途的新请求 loading
      if (seq === clusterAssignOptionsSeq) clusterAssignLoading.value = false
    }
  }

  /** 开始人脸聚合聚类 */
  async function startCluster() {
    clustering.value = true
    try {
      const { task_id, message } = await runFaceCluster()
      Message.success(message)
      await loadClusterTask()
      void pollClusterUntilIdle(task_id)
    } catch (e) {
      Message.error(getApiErrorMessage(e, '创建聚类任务失败'))
    } finally {
      clustering.value = false
    }
  }

  /** 轮询聚类任务直到终态（2s 间隔；完成后刷新分组） */
  async function pollClusterUntilIdle(taskId: number) {
    await pollTaskUntilIdle({
      taskId,
      intervalMs: 2000,
      refresh: async () => {
        await loadClusterTask()
        return clusterTask.value
      },
      shouldStop: () => disposed,
      onError: (e) => Message.error(getApiErrorMessage(e, '轮询聚类任务失败，已停止刷新')),
      onIdle: loadClusterGroups,
    })
  }

  /** 加载聚合分组（分页） */
  async function loadClusterGroups() {
    const seq = ++groupsSeq
    clusterLoading.value = true
    try {
      const data = await fetchFaceClusterGroups({ page: clusterPage.value, size: 20 })
      if (seq !== groupsSeq) return
      clusterGroups.value = data.items
      clusterTotal.value = data.total
      clusterSummary.value = data.summary
      if (data.items.length === 0 && clusterPage.value > 1 && data.total > 0) {
        const nextPage = Math.max(1, Math.ceil(data.total / 20))
        if (nextPage < clusterPage.value) {
          clusterPage.value = nextPage
          await loadClusterGroups()
        }
      }
    } catch (e) {
      if (seq !== groupsSeq) return
      clusterGroups.value = []
      clusterTotal.value = 0
      Message.error(getApiErrorMessage(e, '加载聚合分组失败'))
    } finally {
      if (seq === groupsSeq) clusterLoading.value = false
    }
  }

  /** 展开/收起某分组：加载组内人脸明细 */
  async function toggleGroupDetail(group: FaceClusterGroup) {
    if (expandedGroupId.value === group.group_id) {
      expandedGroupId.value = null
      groupDetailSeq += 1
      groupDetailItems.value = []
      groupDetailTotal.value = 0
      groupDetailLoading.value = false
      groupChecked.value = new Set()
      return
    }
    expandedGroupId.value = group.group_id
    groupDetailItems.value = []
    groupDetailTotal.value = 0
    groupChecked.value = new Set()
    groupDetailPage.value = 1
    await loadGroupDetail()
  }

  async function loadGroupDetail() {
    if (expandedGroupId.value === null) return
    const seq = ++groupDetailSeq
    const requestGroupId = expandedGroupId.value
    groupDetailLoading.value = true
    try {
      const data = await fetchFaceClusterDetections(expandedGroupId.value, {
        page: groupDetailPage.value,
        size: 50,
      })
      if (seq !== groupDetailSeq || expandedGroupId.value !== requestGroupId) return
      groupDetailItems.value = data.items
      groupDetailTotal.value = data.total
      if (data.items.length === 0 && groupDetailPage.value > 1 && data.total > 0) {
        const nextPage = Math.max(1, Math.ceil(data.total / 50))
        if (nextPage < groupDetailPage.value) {
          groupDetailPage.value = nextPage
          await loadGroupDetail()
        }
      }
    } catch (e) {
      if (seq !== groupDetailSeq || expandedGroupId.value !== requestGroupId) return
      groupDetailItems.value = []
      groupDetailTotal.value = 0
      Message.error(getApiErrorMessage(e, '加载组内人脸失败'))
    } finally {
      if (seq === groupDetailSeq) groupDetailLoading.value = false
    }
  }

  /** 整组指派给所选人物（复用 confirm 批量指派链路） */
  async function assignGroup(group: FaceClusterGroup) {
    if (!clusterAssignPersonId.value) {
      Message.warning('请选择要指派的人物')
      return
    }
    const targetIds = group.detection_ids ?? []
    if (targetIds.length === 0) {
      Message.warning('该组没有可指派的人脸')
      return
    }
    groupActionBusy.value = true
    try {
      const result = await confirmFaceScan(
        'confirm',
        targetIds.map((id) => ({
          detection_id: id,
          person_type: clusterAssignKind.value,
          person_id: clusterAssignPersonId.value,
        })),
      )
      Message.success(
        `已整组指派 ${result.confirmed} 条${result.skipped ? `（跳过 ${result.skipped} 条）` : ''}`,
      )
      groupChecked.value.clear()
      await Promise.all([loadClusterGroups(), options.loadUnmatched()])
    } catch (e) {
      Message.error(getApiErrorMessage(e, '整组指派失败'))
    } finally {
      groupActionBusy.value = false
    }
  }

  /** 指派勾选的人脸给所选人物（部分选择后指定博主） */
  async function assignCheckedGroup() {
    if (groupChecked.value.size === 0) {
      Message.warning('请先勾选要指派的人脸')
      return
    }
    if (!clusterAssignPersonId.value) {
      Message.warning('请选择要指派的人物')
      return
    }
    groupActionBusy.value = true
    try {
      const result = await confirmFaceScan(
        'confirm',
        [...groupChecked.value].map((id) => ({
          detection_id: id,
          person_type: clusterAssignKind.value,
          person_id: clusterAssignPersonId.value,
        })),
      )
      Message.success(
        `已指派勾选 ${result.confirmed} 条${result.skipped ? `（跳过 ${result.skipped} 条）` : ''}`,
      )
      groupChecked.value.clear()
      await Promise.all([loadClusterGroups(), options.loadUnmatched()])
    } catch (e) {
      Message.error(getApiErrorMessage(e, '指派勾选失败'))
    } finally {
      groupActionBusy.value = false
    }
  }

  /** 全选当前组全部人脸（跨分页拉全量后勾选；非仅当前页） */
  async function selectAllGroup(group: FaceClusterGroup) {
    const allIds = group.detection_ids ?? []
    if (allIds.length === 0) {
      Message.warning('该组没有可勾选的人脸')
      return
    }
    groupChecked.value = new Set(allIds)
    Message.success(`已全选该组 ${allIds.length} 张人脸`)
  }

  /** 清空当前组勾选 */
  function clearGroupChecked() {
    groupChecked.value = new Set()
  }

  return {
    clusterTask,
    clusterGroups,
    clusterTotal,
    clusterPage,
    clusterSummary,
    clusterLoading,
    clustering,
    expandedGroupId,
    groupDetailItems,
    groupDetailTotal,
    groupDetailPage,
    groupDetailLoading,
    groupChecked,
    groupActionBusy,
    clusterAssignKind,
    clusterAssignPersonId,
    clusterAssignOptions,
    clusterAssignLoading,
    loadClusterAssignOptions,
    loadClusterTask,
    startCluster,
    loadClusterGroups,
    toggleGroupDetail,
    loadGroupDetail,
    assignGroup,
    assignCheckedGroup,
    selectAllGroup,
    clearGroupChecked,
  }
}
