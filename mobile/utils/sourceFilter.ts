/** 来源筛选（含「AI 生成」）在手机端的纯逻辑。
 *
 * 对齐 Web 端 `web/src/utils/sourceLabel.ts` 的 `buildSourceOptions`：选项由
 * `SOURCE_TYPE_LABELS` 生成（新增来源类型只改那一处），首项「全部来源」= 'all'。
 *
 * 与 `utils/rating.ts` 同一套模式：来源筛选和基础胶囊（收藏/已标注）、评分筛选
 * **正交叠加**（「AI 生成 + 收藏」「AI 生成 + ≥3 星」都是合理组合），所以单独成维度，
 * 不塞进互斥的 `FILTER_OPTIONS`。
 */

import type { ListFilter } from '../services/api'
import { SOURCE_TYPE_LABELS } from './sourceLabel'

/** 来源筛选取值：'all' = 不限；其余是后端 source_type 的真实取值 */
export type SourceFilterKey = 'all' | string

/** 来源筛选选项：全部来源 + 全部来源类型（顺序与 Web 端一致） */
export const SOURCE_FILTER_OPTIONS: { key: SourceFilterKey; label: string }[] = [
  { key: 'all', label: '全部来源' },
  ...Object.entries(SOURCE_TYPE_LABELS).map(([key, label]) => ({ key, label })),
]

/** 把来源筛选叠加到已有筛选上（返回新对象，不修改入参） */
export function mergeSourceFilter(base: ListFilter, key: SourceFilterKey): ListFilter {
  const next: ListFilter = { ...base }
  if (key && key !== 'all') next.source_type = key
  return next
}

/** 来源筛选当前值的展示文案（'all' / 空 → 全部来源） */
export function sourceFilterLabel(key: SourceFilterKey | null | undefined): string {
  if (!key || key === 'all') return '全部来源'
  // 同 sourceLabel：不能直接索引，原型链键（toString/__proto__ 等）会返回对象
  return Object.prototype.hasOwnProperty.call(SOURCE_TYPE_LABELS, key)
    ? SOURCE_TYPE_LABELS[key]
    : key
}
