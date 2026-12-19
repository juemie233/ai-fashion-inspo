/** 小红书采集（Spider_XHS）：模式选项、提交参数构造、错误分类。
 *
 * 接口契约见 backend/app/schemas/spider_xhs.py：
 * - mode：note 单篇 / search 关键词 / user 博主主页 / likes 赞过 / collects 收藏（comments 不移植）；
 * - search 用 query；其余用 url；limit 1~200（默认 20）；sort_type / note_type 暂不暴露（后端默认 0）。
 * 错误按「Cookie / 风控 / 环境 / 其它」四类归类，与抖音 f2 采集同一套口径（utils/f2Errors.ts）。
 */

export type XhsMode = 'search' | 'note' | 'user' | 'likes' | 'collects'

export interface XhsModeOption {
  key: XhsMode
  label: string
  /** search 用 query，其余用 url */
  needsQuery: boolean
  placeholder: string
  hint: string
}

export const XHS_MODE_OPTIONS: XhsModeOption[] = [
  {
    key: 'search',
    label: '关键词搜索',
    needsQuery: true,
    placeholder: '关键词，如「通勤穿搭」',
    hint: '采集小红书该关键词下的笔记（综合排序前 N 篇）',
  },
  {
    key: 'note',
    label: '单篇笔记',
    needsQuery: false,
    placeholder: '笔记链接，如 https://www.xiaohongshu.com/explore/...',
    hint: '只采集这一篇笔记',
  },
  {
    key: 'user',
    label: '博主主页',
    needsQuery: false,
    placeholder: '博主主页链接，或博主 user_id',
    hint: '采集该博主主页上的笔记',
  },
  {
    key: 'likes',
    label: 'TA 的赞过',
    needsQuery: false,
    placeholder: '博主主页链接，或博主 user_id',
    hint: '采集该博主点赞过的笔记',
  },
  {
    key: 'collects',
    label: 'TA 的收藏',
    needsQuery: false,
    placeholder: '博主主页链接，或博主 user_id',
    hint: '采集该博主收藏夹里的笔记',
  },
]

export const XHS_LIMIT_MIN = 1
export const XHS_LIMIT_MAX = 200
export const XHS_LIMIT_DEFAULT = 20

export interface XhsFetchPayload {
  mode: XhsMode
  query?: string
  url?: string
  limit: number
}

/** 校验并构造提交载荷；输入不合法时抛出中文 Error（页面侧直接展示） */
export function buildXhsFetchPayload(
  mode: XhsMode,
  text: string,
  limitText: string,
): XhsFetchPayload {
  const option = XHS_MODE_OPTIONS.find((m) => m.key === mode) ?? XHS_MODE_OPTIONS[0]
  const value = text.trim()
  if (!value) {
    throw new Error(option.needsQuery ? '请先填写搜索关键词' : '请先填写笔记链接或博主主页链接')
  }
  const rawLimit = limitText.trim()
  const limit = rawLimit === '' ? XHS_LIMIT_DEFAULT : Number(rawLimit)
  if (
    !Number.isFinite(limit) ||
    !Number.isInteger(limit) ||
    limit < XHS_LIMIT_MIN ||
    limit > XHS_LIMIT_MAX
  ) {
    throw new Error(`采集条数需在 ${XHS_LIMIT_MIN}~${XHS_LIMIT_MAX} 之间`)
  }
  return option.needsQuery
    ? { mode: option.key, query: value, limit }
    : { mode: option.key, url: value, limit }
}

export type XhsErrorKind = 'cookie' | 'risk' | 'env' | 'other'

export interface XhsErrorInfo {
  kind: XhsErrorKind
  title: string
  hint: string
}

/**
 * 把后端/桥接返回的原始错误归成四类，给用户一句「下一步做什么」。
 * 顺序有讲究：Cookie 失效的文案里常带「登录」，要先判；环境问题里的「未找到」也先于其它。
 */
export function classifyXhsError(detail: string): XhsErrorInfo {
  const text = (detail || '').toLowerCase()
  if (
    text.includes('cookie') ||
    text.includes('登录') ||
    text.includes('login')
  ) {
    return {
      kind: 'cookie',
      title: 'Cookie 失效或未配置',
      hint: '在电脑的采集管理页重新获取/导入小红书 Cookie 后再试。',
    }
  }
  if (
    text.includes('风控') ||
    text.includes('验证码') ||
    text.includes('频繁') ||
    text.includes('captcha') ||
    text.includes('滑块') ||
    text.includes('risk')
  ) {
    return {
      kind: 'risk',
      title: '触发风控或验证码',
      hint: '稍等一会儿再试，别连续提交；频繁刷新会加重风控。',
    }
  }
  if (
    text.includes('spider_xhs') ||
    text.includes('spider-xhs') ||
    text.includes('python') ||
    text.includes('node') ||
    text.includes('环境') ||
    text.includes('未找到') ||
    text.includes('目录') ||
    text.includes('桥接')
  ) {
    return {
      kind: 'env',
      title: '采集环境未就绪',
      hint: '按页面顶部的环境状态提示，在电脑上配置好 Spider_XHS（目录 / Python / Node / Cookie）后再试。',
    }
  }
  return {
    kind: 'other',
    title: '采集提交失败',
    hint: '可以查看任务详情，或稍后重试。',
  }
}
