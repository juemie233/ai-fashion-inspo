/** API 错误文案提取：统一从 axios 错误中取后端 detail，消除各处的重复解析。 */

/** 从 axios 错误里取后端回传的 X-Request-ID（请求关联 ID） */
function extractRequestId(e: unknown): string {
  if (!e || typeof e !== 'object') return ''
  const headers = (e as { response?: { headers?: Record<string, unknown> } }).response?.headers
  const requestId = headers?.['x-request-id']
  return typeof requestId === 'string' ? requestId : ''
}

/** 把 FastAPI 单条校验错误（{loc, msg, type}）拼成可读中文；无法解析时返回空串。 */
function describeValidationItem(item: unknown): string {
  if (typeof item === 'string') return item.trim()
  if (!item || typeof item !== 'object') return ''
  const obj = item as { loc?: unknown; msg?: unknown }
  const locParts = Array.isArray(obj.loc)
    ? obj.loc
        .map((part) => String(part))
        // body/query/path 只是参数来源，保留字段路径即可
        .filter((part) => part !== 'body' && part !== 'query' && part !== 'path')
    : []
  const msg = typeof obj.msg === 'string' ? obj.msg.trim() : ''
  if (locParts.length && msg) return `${locParts.join('.')}：${msg}`
  return msg
}

/** 把后端对象型 detail（如 {error, hint} / {error, hint, command}）收敛成可读中文。 */
function describeDetailObject(detail: Record<string, unknown>): string {
  const parts: string[] = []
  for (const key of ['error', 'message', 'msg', 'detail', 'hint']) {
    const value = detail[key]
    if (typeof value === 'string' && value.trim()) parts.push(value.trim())
  }
  return [...new Set(parts)].join('；')
}

/**
 * 从未知错误中提取可展示的文案（优先后端 detail，其次 error.message）。
 *
 * 后端错误响应为 `{ "detail": "..." }`；FastAPI 422 校验错误 detail 为数组，
 * 采集任务等业务还会返回对象型 detail（`{error, hint, command?}`）；这里统一收敛成
 * 可读中文，避免把 `[object Object]`/英文 axios 文案直接抛给用户。
 *
 * 响应带 `X-Request-ID` 时在末尾附上请求 ID（P1-3）：用户报障贴这句，
 * 开发者即可 `grep 'req=<id>' logs/backend.log` 定位同一次请求的完整日志。
 *
 * @param e 捕获到的异常（axios error / 任意 throw）
 * @param fallback 无法提取时的兜底文案
 * @returns 展示用错误信息
 */
export function getApiErrorMessage(e: unknown, fallback = '操作失败'): string {
  const requestId = extractRequestId(e)
  const suffix = requestId ? `（请求ID: ${requestId}）` : ''
  if (e && typeof e === 'object') {
    const err = e as {
      code?: string
      response?: { data?: unknown }
      message?: string
    }
    const data = err.response?.data as { detail?: unknown } | undefined
    if (typeof data?.detail === 'string' && data.detail.trim()) {
      return `${data.detail}${suffix}`
    }
    if (Array.isArray(data?.detail)) {
      const readable = data.detail
        .map(describeValidationItem)
        .filter(Boolean)
        .slice(0, 3)
        .join('；')
      return `${readable ? `请求参数校验失败：${readable}` : '请求参数校验失败'}${suffix}`
    }
    if (data?.detail && typeof data.detail === 'object') {
      const readable = describeDetailObject(data.detail as Record<string, unknown>)
      if (readable) return `${readable}${suffix}`
    }
    // axios 超时：错误里通常是英文 "timeout of 30000ms exceeded"，直接展示不友好；
    // 明确告诉用户请求超时且后台可能仍在处理，避免误以为「没有执行」。
    if (
      err.code === 'ECONNABORTED' ||
      err.code === 'ETIMEDOUT' ||
      (typeof err.message === 'string' && /timeout/i.test(err.message))
    ) {
      return `请求超时：后端可能仍在处理，请稍后重试${suffix}`
    }
    if (typeof err.message === 'string' && err.message) {
      return `${err.message}${suffix}`
    }
  }
  return `${fallback}${suffix}`
}
