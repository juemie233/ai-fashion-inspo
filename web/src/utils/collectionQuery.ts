/** 素材库筛选状态 → 智能合集 query_json 的序列化与反序列化。
 *
 * 口径保证：素材库怎么筛、智能合集就怎么算（见 docs/features/收藏合集两级结构.md 二）。
 * 注意素材库的标签筛选是「标签名」，保存为智能合集时经 tagsStore 映射为 tag_id；
 * 质量审核筛选（quality）暂不在智能合集条件内（契约字段未包含）。
 */

import type { SmartCollectionQuery } from '@/api/collections'

/** 素材库筛选状态（HomeView 的筛选 ref 子集，全部为字符串/字符串数组原始形态） */
export interface BrowseFilterState {
  source: string // 'all' | 具体来源
  media: string // 'all' | 'image' | 'video'
  status: string // 'all' | 'done' | 'pending' | 'untagged' | 'favorites'
  quality: string
  tags: string[] // 标签名列表
  color: string // 主色调 hex（智能合集条件暂不包含颜色，忽略）
  ratingMin: string // '' | '1'~'5'
  keyword: string // 关键词（空串 = 无；素材库暂无关键词输入，预留）
}

/** 标签名 → ID 映射器（由调用方从 tagsStore.groups 构建后传入） */
export type TagNameToId = (name: string) => number | undefined

/** 智能合集契约暂未支持、但素材库筛选器可开启的条件（保存前必须拦截并提示） */
const SMART_UNSUPPORTED_STATUS: Record<string, string> = {
  done: '已分析',
  pending: '未分析',
  untagged: '无标签',
}
const SMART_UNSUPPORTED_QUALITY: Record<string, string> = {
  pending: '待审核',
  approved: '已通过',
  rejected: '已拒绝',
  ai: 'AI 标记',
}

/**
 * 返回当前筛选里「智能合集契约暂不支持」的条件中文名列表。
 *
 * 为什么需要：buildSmartQuery 无法表达这些条件，若不拦截就会静默丢条件，
 * 保存出范围更宽、与当前所见不一致的合集。调用方应在保存前判断并提示。
 */
export function unsupportedSmartFilterLabels(f: BrowseFilterState): string[] {
  const labels: string[] = []
  const statusLabel = SMART_UNSUPPORTED_STATUS[f.status]
  if (statusLabel) labels.push(statusLabel)
  if (f.quality && f.quality !== 'all') {
    labels.push(SMART_UNSUPPORTED_QUALITY[f.quality] ?? f.quality)
  }
  if (f.color) labels.push('主色调')
  return labels
}

/** 把素材库筛选状态序列化为智能合集条件；无任何有效条件时返回空条件对象 */
export function buildSmartQuery(f: BrowseFilterState, nameToId: TagNameToId): SmartCollectionQuery {
  const query: SmartCollectionQuery = {}

  if (f.keyword && f.keyword.trim()) query.keyword = f.keyword.trim()
  if (f.source && f.source !== 'all') query.source_types = [f.source]
  if (f.media && f.media !== 'all') query.media_type = f.media as 'image' | 'video'
  if (f.status === 'favorites') query.is_favorite = true
  const rating = parseInt(f.ratingMin, 10)
  if (!Number.isNaN(rating) && rating > 0) query.min_rating = rating

  const tagIds = (f.tags || []).map(nameToId).filter((id): id is number => id !== undefined)
  if (tagIds.length > 0) {
    query.tag_ids = tagIds
    query.tag_mode = 'and' // 素材库标签筛选语义为「需同时包含」= AND
  }

  // 日期范围：素材库浏览页暂无日期筛选，预留字段（保持 null 即不限）
  return query
}

/** 判断筛选状态是否「有实质条件」（决定保存为合集按钮的提示文案）。
 *
 * 标签按**名称数组**判断：标签名→ID 需要 tagsStore 才能在保存时映射，
 * 这里不能依赖映射结果（传空映射会让 tag_ids 恒为空，仅标签筛选被误判成无条件）。
 * 质量/颜色/状态（已分析、未分析、无标签）虽然智能合集暂不支持，但用户确实
 * 设置了筛选条件，也必须算「有实质条件」，否则弹窗会误报「当前没有筛选条件」。
 */
export function hasActiveFilters(f: BrowseFilterState): boolean {
  const q = buildSmartQuery(f, () => undefined)
  return (
    !!q.keyword ||
    (q.source_types?.length ?? 0) > 0 ||
    !!q.media_type ||
    q.is_favorite === true ||
    (q.min_rating ?? 0) > 0 ||
    (f.tags?.length ?? 0) > 0 ||
    (!!f.status && f.status !== 'all') ||
    (!!f.quality && f.quality !== 'all') ||
    !!f.color
  )
}

/** 把智能合集条件反序列化为人读的条件摘要（合集页展示用） */
export function describeSmartQuery(
  q: SmartCollectionQuery | null,
  idToName: (id: number) => string | undefined,
  sourceLabel: (value: string) => string,
): string {
  if (!q) return ''
  const parts: string[] = []
  if (q.keyword) parts.push(`关键词「${q.keyword}」`)
  const tagNames = (q.tag_ids || []).map(idToName).filter(Boolean)
  if (tagNames.length > 0) {
    const joiner = q.tag_mode === 'or' ? ' 或 ' : ' + '
    parts.push(`标签 ${tagNames.join(joiner)}`)
  }
  if (q.source_types?.length) {
    parts.push(q.source_types.map(sourceLabel).join('、'))
  }
  if (q.media_type) parts.push(q.media_type === 'image' ? '图片' : '视频')
  if (q.is_favorite) parts.push('仅收藏')
  if (q.min_rating) parts.push(`${q.min_rating} 星及以上`)
  if (q.start_date || q.end_date) {
    parts.push(`${q.start_date || '…'} ~ ${q.end_date || '…'}`)
  }
  return parts.length > 0 ? parts.join(' · ') : '全部素材'
}
