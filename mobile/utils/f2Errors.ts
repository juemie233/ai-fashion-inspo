/** f2 采集的错误归类：把后端 400 detail 翻成人话 + 下一步动作。
 *
 * 为什么不能直接把 detail 甩给用户：`/f2-collects` 的失败原因跨度极大——
 * Cookie 失效（要去电脑跑一次 f2 登录）、抖音风控（稍后重试）、f2 没装 / 模块缺失
 * （环境问题）、配置路径不对……用户看到「No module named ...」只会更迷惑。
 * 这里做三分类 + 兜底原文（折叠在「详情」里），与 Web 端采集页的口径一致。
 */

/** 归类结果：kind 决定标题与图标，hint 是去哪修、action 是可执行建议 */
export type F2ErrorKind = 'cookie' | 'rate_limit' | 'env' | 'other'

export interface F2ErrorInfo {
  kind: F2ErrorKind
  title: string
  hint: string
  /** 原始错误文本（供「详情」折叠展示，便于贴给维护者） */
  raw: string
}

/** 从 axios 错误里取后端 detail（字符串或数组都认） */
export function f2ErrorDetail(error: unknown): string {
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

/** 按关键词归类（顺序有意义：Cookie 失效的报错里也可能出现 403/风控字样） */
export function classifyF2Error(detail: string): F2ErrorKind {
  const text = (detail || '').toLowerCase()
  if (!text) return 'other'
  if (text.includes('cookie') || text.includes('登录') || text.includes('未登录')) return 'cookie'
  if (
    text.includes('no module') ||
    text.includes('modulenotfound') ||
    text.includes('未找到 f2') ||
    text.includes('f2 未安装') ||
    text.includes('没有找到 f2') ||
    text.includes('configmanager')
  ) {
    return 'env'
  }
  if (text.includes('风控') || text.includes('403') || text.includes('频繁') || text.includes('验证码')) {
    return 'rate_limit'
  }
  return 'other'
}

/** 归类 + 生成可展示的文案 */
export function describeF2Error(error: unknown): F2ErrorInfo {
  const raw = f2ErrorDetail(error)
  const kind = classifyF2Error(raw)
  const table: Record<F2ErrorKind, { title: string; hint: string }> = {
    cookie: {
      title: '抖音登录态失效',
      hint: '请在电脑上手动跑一次 f2 重新登录（更新 f2 配置里的 cookie），再回到这里重试。',
    },
    rate_limit: {
      title: '抖音接口触发了风控',
      hint: '等几分钟再试；频繁刷新会加重风控，建议一次只拉一两个收藏夹。',
    },
    env: {
      title: '电脑上的 f2 环境不可用',
      hint: '检查后端所在机器的 f2 工作目录与依赖（本次是代码/环境问题，不是你的 Cookie）。',
    },
    other: {
      title: '读取收藏夹失败',
      hint: '稍后重试；若反复失败，展开下方「详情」把原文发给维护者。',
    },
  }
  return { kind, raw, ...table[kind] }
}
