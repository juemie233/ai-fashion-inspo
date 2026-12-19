/** 组合分析结果对比/应用/回滚相关请求的错误文案（面向用户的中文）。 */

import { getApiErrorMessage } from '@/utils/apiError'

/**
 * 把组合分析相关请求错误收敛成中文可读文案。
 *
 * - 后端带中文 detail（400/409 业务提示、404、422 校验错误）→ 原样透传（含 request ID）；
 * - 无 detail 的 HTTP 错误 → 中文兜底 + HTTP 状态码；
 * - 网络异常（无 response，如后端未启动/断网）→ 中文提示，不把英文 "Network Error" 直接抛给用户。
 *
 * 参数 `fallback` 说明动作（如「加载组合对比失败」），保证提示与当前操作对应。
 */
export function describeAnalysisReviewError(e: unknown, fallback: string): string {
  const err = e as
    { response?: { data?: { detail?: unknown }; status?: number } } | null | undefined
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return getApiErrorMessage(e, fallback)
  if (Array.isArray(detail)) return getApiErrorMessage(e, fallback)
  if (detail && typeof detail === 'object') return getApiErrorMessage(e, fallback)
  if (err?.response) {
    const status = err.response.status
    return status ? `${fallback}（HTTP ${status}），请稍后重试` : `${fallback}，请稍后重试`
  }
  return `${fallback}：网络异常，无法连接后端服务，请检查网络或确认后端已启动后重试`
}
