/** 服饰鞋履单品提取与独立素材库 API（2026-12-18）。 */

import apiClient from '@/api/client'
import { getFileUrl } from '@/api/inspirations'
import type {
  GarmentConfirmCandidate,
  GarmentConfirmResponse,
  GarmentExtractItemPayload,
  GarmentExtractResponse,
  GarmentExtractionJob,
  GarmentItem,
  GarmentListParams,
  GarmentListResponse,
  GarmentUpdatePayload,
} from '@/types/garment'

/** 正式单品图/缩略图 URL（相对 storage 路径 → /api/files/...） */
export function garmentImageUrl(path: string | null | undefined): string {
  return path ? getFileUrl(path) : ''
}

/** 创建单品提取任务（异步；返回 job_id/task_id） */
export async function startGarmentExtraction(payload: {
  inspiration_id: string
  items?: GarmentExtractItemPayload[]
}): Promise<GarmentExtractResponse> {
  const { data } = await apiClient.post<GarmentExtractResponse>('/garments/extract', payload)
  return data
}

/** 查询提取任务状态 + 候选列表 */
export async function fetchGarmentExtractionJob(jobId: number): Promise<GarmentExtractionJob> {
  const { data } = await apiClient.get<GarmentExtractionJob>(`/garments/extraction-jobs/${jobId}`)
  return data
}

/** 查询某素材最近一个进行中的提取任务（恢复轮询用；没有返回 null） */
export async function fetchLatestGarmentJob(
  inspirationId: string,
): Promise<GarmentExtractionJob | null> {
  try {
    const { data } = await apiClient.get<GarmentExtractionJob>('/garments/extraction-jobs/latest', {
      params: { inspiration_id: inspirationId },
    })
    return data
  } catch (e) {
    const status = (e as { response?: { status?: number } }).response?.status
    if (status === 404) return null
    throw e
  }
}

/** 确认候选入库（可逐项改名/改类目/改颜色） */
export async function confirmGarmentCandidates(
  jobId: number,
  candidates: GarmentConfirmCandidate[],
): Promise<GarmentConfirmResponse> {
  const { data } = await apiClient.post<GarmentConfirmResponse>(
    `/garments/extraction-jobs/${jobId}/confirm`,
    { candidates },
  )
  return data
}

/** 丢弃提取任务（删除候选目录与任务记录） */
export async function discardGarmentExtractionJob(jobId: number): Promise<void> {
  await apiClient.delete(`/garments/extraction-jobs/${jobId}`)
}

/** 分页查询独立单品素材库 */
export async function fetchGarments(params: GarmentListParams = {}): Promise<GarmentListResponse> {
  const { data } = await apiClient.get<GarmentListResponse>('/garments', { params })
  return data
}

/** 单个单品详情 */
export async function fetchGarment(id: number): Promise<GarmentItem> {
  const { data } = await apiClient.get<GarmentItem>(`/garments/${id}`)
  return data
}

/** 修改单品的名称/类目/颜色 */
export async function updateGarment(
  id: number,
  payload: GarmentUpdatePayload,
): Promise<GarmentItem> {
  const { data } = await apiClient.patch<GarmentItem>(`/garments/${id}`, payload)
  return data
}

/** 删除单品素材（物理删除记录与文件） */
export async function deleteGarment(id: number): Promise<void> {
  await apiClient.delete(`/garments/${id}`)
}
