/** 平板/大屏布局工具：宽屏双栏断点 + 网格列数（既有行为回归）。 */

import {
  gridColumns,
  isWideDetail,
  LARGE_SCREEN_BREAKPOINT,
  WIDE_DETAIL_BREAKPOINT,
} from '../utils/layout'

describe('isWideDetail（双栏断点 768dp）', () => {
  it('阈值常量：双栏断点比大屏断点 600 更宽', () => {
    expect(WIDE_DETAIL_BREAKPOINT).toBe(768)
    expect(WIDE_DETAIL_BREAKPOINT).toBeGreaterThan(LARGE_SCREEN_BREAKPOINT)
  })

  it('≥768 才开双栏；手机与小平板（<768）保持单栏', () => {
    expect(isWideDetail(768)).toBe(true)
    expect(isWideDetail(1024)).toBe(true)
    expect(isWideDetail(767)).toBe(false)
    expect(isWideDetail(390)).toBe(false)
  })

  it('非法宽度不开双栏', () => {
    expect(isWideDetail(Number.NaN)).toBe(false)
    expect(isWideDetail(-1)).toBe(false)
  })
})

describe('gridColumns（既有行为回归）', () => {
  it('手机 2 列、600dp 以上 3 列、900dp 以上 4 列（上限 maxColumns）', () => {
    expect(gridColumns(390)).toBe(2)
    expect(gridColumns(600)).toBe(3)
    expect(gridColumns(900)).toBe(3) // 默认 maxColumns=3
    expect(gridColumns(900, 4)).toBe(4)
  })
})
