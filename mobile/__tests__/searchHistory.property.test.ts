/** 最近搜索记录（AsyncStorage）的属性测试（fast-check）。 */

import fc from 'fast-check'
import {
  MAX_HISTORY,
  clearSearchHistory,
  loadSearchHistory,
  pushSearchHistory,
} from '../utils/searchHistory'

describe('searchHistory 属性测试', () => {
  beforeEach(async () => {
    await clearSearchHistory()
  })

  it('任意搜索序列都满足去重置顶、无空串、不超上限', async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.array(fc.string({ maxLength: 8 }), { maxLength: 15 }),
        async (terms) => {
          await clearSearchHistory()
          const expected: string[] = []
          for (const term of terms) {
            const out = await pushSearchHistory(term)
            const value = term.trim()
            if (value) {
              const next = [value, ...expected.filter((item) => item !== value)].slice(
                0,
                MAX_HISTORY,
              )
              expected.length = 0
              expected.push(...next)
            }
            expect(out).toEqual(expected)
            expect(out.length).toBeLessThanOrEqual(MAX_HISTORY)
            expect(new Set(out).size).toBe(out.length)
            expect(out.every((item) => item.length > 0 && item === item.trim())).toBe(true)
            expect(await loadSearchHistory()).toEqual(out)
          }
        },
      ),
    )
  })

  it('空串/纯空白搜索不改变历史，清空后读取为空', async () => {
    await pushSearchHistory('连衣裙')
    expect(await pushSearchHistory('   ')).toEqual(['连衣裙'])
    await clearSearchHistory()
    expect(await loadSearchHistory()).toEqual([])
  })
})
