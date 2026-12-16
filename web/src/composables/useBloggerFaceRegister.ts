/** 博主人脸特征注册逻辑：上传照片 与/或 从已关联素材中选择图片（合计 1~5 张）。 */

import { ref, watch, type ComputedRef, type Ref } from 'vue'
import { Message, type FileItem } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { bloggersApi, type PersonInspiration } from '@/api/persons'

/** 照片与素材合计上限（后端同款限制） */
const FACE_MAX_TOTAL = 5

interface Options {
  personId: Ref<number>
  api: ComputedRef<typeof bloggersApi>
  /** 人脸绑定变化（注册/注销）后的回调：父组件据此刷新素材瀑布流与统计 */
  onChanged?: () => void | Promise<void>
}

export function useBloggerFaceRegister({ personId, api, onChanged }: Options) {
  const faceStatus = ref<{ registered: boolean; updated_at?: string | null } | null>(null)
  /** 人脸注册来源选项卡：upload 上传照片 / inspiration 从素材选择 */
  const faceTab = ref<'upload' | 'inspiration'>('upload')
  /** 已选正脸照片（UploadFileInfo 结构：支持多选/缩略图预览/单张删除） */
  const faceFileList = ref<FileItem[]>([])
  const faceUploading = ref(false)
  /** 注销人脸进行中 */
  const faceUnregistering = ref(false)

  // ── 素材选择状态（Tab2：该博主已关联素材的缩略图网格，勾选参与注册）──
  const faceInspItems = ref<PersonInspiration[]>([])
  const faceInspTotal = ref(0)
  const faceInspPage = ref(1)
  const faceInspPageSize = 30
  const faceInspLoading = ref(false)
  /** 已勾选的素材 ID（限制最多 5 张，与上传照片合计不超过 5） */
  const selectedFaceInspIds = ref<Set<string>>(new Set())
  let statusSeq = 0
  let inspSeq = 0
  let registerSeq = 0
  let unregisterSeq = 0

  /** 加载该博主已关联素材（分页，供人脸注册选择） */
  async function loadFaceInspirations(page: number = 1) {
    const seq = ++inspSeq
    const requestPersonId = personId.value
    faceInspLoading.value = true
    try {
      const data = await api.value.fetchInspirations(requestPersonId, page, faceInspPageSize)
      if (seq !== inspSeq || personId.value !== requestPersonId) return
      faceInspItems.value = data.items ?? []
      faceInspTotal.value = data.total ?? 0
      faceInspPage.value = page
    } catch {
      if (seq !== inspSeq) return
      faceInspItems.value = []
      faceInspTotal.value = 0
      Message.error('加载素材失败')
    } finally {
      if (seq === inspSeq) faceInspLoading.value = false
    }
  }

  /** 勾选/取消素材（最多 5 张，超出提示） */
  function toggleFaceInsp(id: string) {
    const next = new Set(selectedFaceInspIds.value)
    if (next.has(id)) {
      next.delete(id)
    } else {
      const uploadCount = faceFileList.value.filter((f) => !!f.file).length
      if (next.size + uploadCount >= FACE_MAX_TOTAL) {
        Message.warning('照片与素材合计最多 5 张')
        return
      }
      next.add(id)
    }
    selectedFaceInspIds.value = next
  }

  async function loadFaceStatus() {
    const seq = ++statusSeq
    const requestPersonId = personId.value
    try {
      const status = await api.value.fetchFaceStatus(requestPersonId)
      if (seq !== statusSeq || personId.value !== requestPersonId) return
      faceStatus.value = status
    } catch {
      if (seq !== statusSeq || personId.value !== requestPersonId) return
      faceStatus.value = null
      // 人脸状态加载失败不阻塞详情页
    }
  }

  /** 注册 / 重新注册博主人脸（上传照片 + 已选素材可混合；重复注册覆盖旧特征） */
  async function handleRegisterFace() {
    const files = faceFileList.value.map((f) => f.file).filter((f): f is File => !!f)
    const selectedIds = [...selectedFaceInspIds.value]
    if (files.length === 0 && selectedIds.length === 0) {
      Message.warning('请选择照片或勾选素材（合计 1~5 张）')
      return
    }
    if (files.length + selectedIds.length > FACE_MAX_TOTAL) {
      Message.warning('照片与素材合计最多 5 张')
      return
    }
    const seq = ++registerSeq
    const requestPersonId = personId.value
    faceUploading.value = true
    try {
      const r = await api.value.registerFace(requestPersonId, files, selectedIds)
      if (seq !== registerSeq || personId.value !== requestPersonId) return
      const skipped = (r.photo_results ?? []).filter((p) => p.status === 'skipped')
      const sourceLabel = (p: { source?: string }) => (p.source === 'inspiration' ? '素材' : '照片')
      let detail = ''
      if (skipped.length > 0) {
        detail =
          '；已跳过：' +
          skipped
            .map((p) => `第${p.index}张${sourceLabel(p)}：${p.message ?? '未检出清晰人脸'}`)
            .join('；')
      }
      const warnings = r.warnings ?? []
      if (warnings.length > 0) {
        detail += `；${warnings.join('；')}`
      }
      if (detail) {
        Message.warning({
          content: `注册成功（${r.photos_used ?? 0}/${r.photos_total ?? 0} 张图片检出人脸）${detail}`,
          duration: 8000,
        })
      } else {
        Message.success(
          `人脸注册成功（${r.photos_used ?? 0}/${r.photos_total ?? 0} 张图片检出人脸）`,
        )
      }
      faceFileList.value = []
      selectedFaceInspIds.value = new Set()
      await loadFaceStatus()
      await onChanged?.()
    } catch (e) {
      if (seq !== registerSeq || personId.value !== requestPersonId) return
      Message.error(getApiErrorMessage(e, '人脸注册失败'))
    } finally {
      if (seq === registerSeq) faceUploading.value = false
    }
  }

  /** 注销人脸：删除特征、回退全部人脸匹配记录、解除全部素材归属（博主账号保留） */
  async function handleUnregisterFace() {
    const seq = ++unregisterSeq
    const requestPersonId = personId.value
    faceUnregistering.value = true
    try {
      const r = await api.value.unregisterFace(requestPersonId)
      if (seq !== unregisterSeq || personId.value !== requestPersonId) return
      Message.success(
        `已注销人脸：回退人脸匹配 ${r.face_detections_cleared} 条、解除素材归属 ${r.inspirations_unlinked} 条`,
      )
      faceFileList.value = []
      selectedFaceInspIds.value = new Set()
      await loadFaceStatus()
      await onChanged?.()
    } catch (e) {
      if (seq !== unregisterSeq || personId.value !== requestPersonId) return
      Message.error(getApiErrorMessage(e, '注销人脸失败'))
    } finally {
      if (seq === unregisterSeq) faceUnregistering.value = false
    }
  }

  /** 人物切换时重置人脸注册的素材选择状态 */
  function reset() {
    registerSeq += 1
    unregisterSeq += 1
    faceTab.value = 'upload'
    faceFileList.value = []
    faceUploading.value = false
    faceUnregistering.value = false
    faceStatus.value = null
    inspSeq += 1
    faceInspLoading.value = false
    faceInspItems.value = []
    faceInspPage.value = 1
    selectedFaceInspIds.value = new Set()
  }

  /** 切换到「从素材选择」Tab 时首次加载该博主素材 */
  watch(faceTab, (tab) => {
    if (tab === 'inspiration' && faceInspItems.value.length === 0) {
      loadFaceInspirations(1)
    }
  })

  watch(
    personId,
    () => {
      reset()
      loadFaceStatus()
    },
    { immediate: true },
  )

  return {
    faceStatus,
    faceTab,
    faceFileList,
    faceUploading,
    faceUnregistering,
    faceInspItems,
    faceInspTotal,
    faceInspPage,
    faceInspPageSize,
    faceInspLoading,
    selectedFaceInspIds,
    loadFaceInspirations,
    toggleFaceInsp,
    loadFaceStatus,
    handleRegisterFace,
    handleUnregisterFace,
  }
}
