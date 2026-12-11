/** 从后端错误里取可读文案：`{detail: "..."}`（FastAPI 约定）或 Error.message。
 *
 * 为什么需要：axios 抛的是普通对象（`error.response.data.detail`），页面里写
 * `e instanceof Error ? e.message : '失败'` 永远拿不到后端的**中文原因**，用户只能看到
 * 笼统的「操作失败」。统一走这里，别在每个 catch 里各写一份。
 */

/** 取 `detail` 字符串：兼容 detail 是字符串、数组（FastAPI 校验错误）、或缺失 */
export function extractApiDetail(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string') return detail.trim()
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (item as { msg?: unknown })?.msg)
      .filter((msg): msg is string => typeof msg === 'string')
      .join('；')
  }
  const message = (error as { message?: unknown })?.message
  return typeof message === 'string' ? message.trim() : ''
}

/** 取「给用户看的」错误文案：优先后端 detail，其次 Error.message，最后兜底 */
export function apiErrorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  const detail = extractApiDetail(error)
  return detail || fallback
}
