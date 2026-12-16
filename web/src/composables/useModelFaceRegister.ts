/** 模特人脸特征注册逻辑（从写真照片组，Top-5 高质量人脸平均池化）。 */

import { ref, watch, type ComputedRef, type Ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { modelsApi, type ModelFaceStatus } from '@/api/persons'

interface Options {
  personId: Ref<number>
  api: ComputedRef<typeof modelsApi>
  /** 注册成功后通知父级刷新人物详情/头部状态 */
  onChanged?: () => void
}

export function useModelFaceRegister({ personId, api, onChanged }: Options) {
  const modelFaceStatus = ref<ModelFaceStatus | null>(null)
  const modelFaceBusy = ref(false)
  let statusSeq = 0
  let registerSeq = 0

  async function loadModelFaceStatus() {
    const seq = ++statusSeq
    const requestPersonId = personId.value
    try {
      const status = await api.value.fetchFaceStatus(requestPersonId)
      if (seq !== statusSeq || personId.value !== requestPersonId) return
      modelFaceStatus.value = status
    } catch {
      if (seq !== statusSeq || personId.value !== requestPersonId) return
      modelFaceStatus.value = null
      // 人脸状态加载失败不阻塞详情页
    }
  }

  /** 从照片组注册/重新注册模特人脸（重复注册覆盖旧特征） */
  async function handleRegisterModelFace() {
    const seq = ++registerSeq
    const requestPersonId = personId.value
    modelFaceBusy.value = true
    try {
      const r = await api.value.registerFace(requestPersonId, 5)
      // 请求期间已切换模特（或又发起了新的注册）：旧响应整体丢弃，不写状态也不提示
      if (seq !== registerSeq || personId.value !== requestPersonId) return
      // 注册结果比任何更早发出的状态加载更新：作废在途的旧状态响应，防止它把「已注册」覆盖回旧值
      statusSeq += 1
      modelFaceStatus.value = {
        registered: true,
        model_id: r.model_id,
        updated_at: r.updated_at,
      }
      const warningText = r.warnings?.length ? `，${r.warnings.length} 条照片跳过警告` : ''
      Message.success(`已从照片组注册人脸（使用 ${r.photos_used ?? 0} 张高质量照片${warningText}）`)
      onChanged?.()
    } catch (e) {
      // 旧模特的失败也属于过期响应：不能在新模特的页面上弹旧错误
      if (seq !== registerSeq || personId.value !== requestPersonId) return
      Message.error(getApiErrorMessage(e, '注册失败'))
    } finally {
      // busy 只由最新一次注册请求复位（切换模特时由 watch 复位，避免旧请求清掉新请求的 loading）
      if (seq === registerSeq) modelFaceBusy.value = false
    }
  }

  watch(
    personId,
    () => {
      statusSeq += 1
      registerSeq += 1
      modelFaceBusy.value = false
      modelFaceStatus.value = null
      loadModelFaceStatus()
    },
    { immediate: true },
  )

  return { modelFaceStatus, modelFaceBusy, loadModelFaceStatus, handleRegisterModelFace }
}
