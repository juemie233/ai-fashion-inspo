/** 评分纯逻辑：评分筛选叠加、文案、点星取消、批量汇总。 */

import {
  mergeRatingFilter,
  ratingLabel,
  summarizeRateResult,
  toggleRating,
  RATING_FILTERS,
  type RatingFilterKey,
} from '../utils/rating'

describe('mergeRatingFilter（与基础筛选正交）', () => {
  it('≥3 星叠加到收藏筛选上，原有条件不丢', () => {
    expect(mergeRatingFilter({ is_favorite: true }, 'gte3')).toEqual({
      is_favorite: true,
      rating_min: 3,
    })
  })

  it('未评分叠加到来源筛选上', () => {
    expect(mergeRatingFilter({ source_type: 'douyin' }, 'unrated')).toEqual({
      source_type: 'douyin',
      unrated: true,
    })
  })

  it("'all' 不带任何评分条件", () => {
    expect(mergeRatingFilter({ tag_status: 'tagged' }, 'all')).toEqual({ tag_status: 'tagged' })
  })

  it('不修改入参（页面里的 filter 是 store 状态）', () => {
    const base = { is_favorite: true }
    mergeRatingFilter(base, 'gte3')
    expect(base).toEqual({ is_favorite: true })
  })

  it('胶囊只列 ≥3 星 / 未评分两项（不限由「取消选中」表达）', () => {
    expect(RATING_FILTERS.map((f) => f.key)).toEqual<RatingFilterKey[]>(['gte3', 'unrated'])
    expect(RATING_FILTERS.map((f) => f.label)).toEqual(['≥3 星', '未评分'])
  })
})

describe('ratingLabel', () => {
  it('0 / 空 / 非法值都显示未评分', () => {
    expect(ratingLabel(0)).toBe('未评分')
    expect(ratingLabel(null)).toBe('未评分')
    expect(ratingLabel(undefined)).toBe('未评分')
    expect(ratingLabel(Number.NaN)).toBe('未评分')
  })

  it('1–5 显示「N 星」，超出上限钳到 5', () => {
    expect(ratingLabel(1)).toBe('1 星')
    expect(ratingLabel(4)).toBe('4 星')
    expect(ratingLabel(9)).toBe('5 星')
  })
})

describe('toggleRating（再点当前分值 = 取消）', () => {
  it('点新分值直接设置', () => {
    expect(toggleRating(0, 3)).toBe(3)
    expect(toggleRating(2, 5)).toBe(5)
  })

  it('点当前分值取消为 0', () => {
    expect(toggleRating(3, 3)).toBe(0)
  })

  it('越界与非法输入被钳制', () => {
    expect(toggleRating(0, 9)).toBe(5)
    expect(toggleRating(0, -2)).toBe(0)
    expect(toggleRating(0, Number.NaN)).toBe(0)
  })
})

describe('summarizeRateResult', () => {
  it('全部成功', () => {
    expect(summarizeRateResult(3, 3)).toEqual({ title: '已打星', message: '已更新 3 张' })
  })

  it('部分失败', () => {
    expect(summarizeRateResult(3, 2, 1)).toEqual({
      title: '部分成功',
      message: '已更新 2 张，失败 1 张',
    })
  })

  it('全部失败', () => {
    expect(summarizeRateResult(2, 0, 2)).toEqual({
      title: '打星失败',
      message: '2 张都没能更新，请检查网络后重试',
    })
  })

  it('没选中素材（防御性分支）', () => {
    expect(summarizeRateResult(0, 0)).toEqual({
      title: '没有选中素材',
      message: '请先选择要打星的素材',
    })
  })
})
