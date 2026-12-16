/** 来源筛选纯逻辑：选项（含 AI 生成）、叠加合并、文案。 */

import {
  SOURCE_FILTER_OPTIONS,
  mergeSourceFilter,
  sourceFilterLabel,
  type SourceFilterKey,
} from '../utils/sourceFilter'
import { SOURCE_TYPE_LABELS } from '../utils/sourceLabel'

describe('来源筛选选项', () => {
  it('首项是「全部来源」，其余与 SOURCE_TYPE_LABELS 一一对应（含 AI 生成）', () => {
    expect(SOURCE_FILTER_OPTIONS[0]).toEqual({ key: 'all', label: '全部来源' })
    expect(SOURCE_FILTER_OPTIONS.slice(1)).toEqual(
      Object.entries(SOURCE_TYPE_LABELS).map(([key, label]) => ({ key, label })),
    )
    expect(SOURCE_FILTER_OPTIONS.find((o) => o.key === 'generated')?.label).toBe('AI 生成')
  })
})

describe('mergeSourceFilter（与基础/评分筛选正交）', () => {
  it('「收藏 + AI 生成」两个条件都保留', () => {
    expect(mergeSourceFilter({ is_favorite: true }, 'generated')).toEqual({
      is_favorite: true,
      source_type: 'generated',
    })
  })

  it('叠加在评分筛选结果上不丢评分条件', () => {
    expect(mergeSourceFilter({ rating_min: 3 }, 'generated')).toEqual({
      rating_min: 3,
      source_type: 'generated',
    })
  })

  it("'all' 不写 source_type", () => {
    expect(mergeSourceFilter({ tag_status: 'tagged' }, 'all')).toEqual({ tag_status: 'tagged' })
  })

  it('不修改入参（页面里的 filter 是 store 状态）', () => {
    const base = { is_favorite: true }
    mergeSourceFilter(base, 'generated')
    expect(base).toEqual({ is_favorite: true })
  })
})

describe('sourceFilterLabel', () => {
  it("'all' / 空 / undefined 都是「全部来源」", () => {
    expect(sourceFilterLabel('all')).toBe('全部来源')
    expect(sourceFilterLabel('')).toBe('全部来源')
    expect(sourceFilterLabel(undefined)).toBe('全部来源')
  })

  it('已知来源显示中文，未知来源回退原值', () => {
    expect(sourceFilterLabel('generated')).toBe('AI 生成')
    expect(sourceFilterLabel('douyin')).toBe('抖音')
    expect(sourceFilterLabel('whatever' as SourceFilterKey)).toBe('whatever')
  })
})
