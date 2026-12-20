/** 批量选择集合操作的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { toggleAllInSet, toggleInSet } from '../setOps'

describe('setOps 属性测试', () => {
  it('toggleInSet 返回新集合、不修改入参且恰好翻转一个元素', () => {
    fc.assert(
      fc.property(
        fc.array(fc.integer({ min: 0, max: 20 }), { maxLength: 20 }),
        fc.integer({ min: 0, max: 20 }),
        (values, value) => {
          const original = new Set(values)
          const snapshot = new Set(original)
          const next = toggleInSet(original, value)
          expect(next).not.toBe(original)
          expect(original).toEqual(snapshot)
          expect(next.has(value)).toBe(!original.has(value))
          if (original.has(value)) {
            expect(next.size).toBe(original.size - 1)
          } else {
            expect(next.size).toBe(original.size + 1)
          }
          for (const item of original) {
            if (item !== value) expect(next.has(item)).toBe(true)
          }
          expect([...toggleInSet(next, value)].sort()).toEqual([...original].sort())
        },
      ),
    )
  })

  it('toggleAllInSet 全选时清空、否则全选，且不修改入参', () => {
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.integer({ min: 0, max: 20 })),
        fc.uniqueArray(fc.integer({ min: 0, max: 20 })),
        (all, selectedValues) => {
          const selected = new Set(selectedValues)
          const snapshot = new Set(selected)
          const allSelected = all.length > 0 && all.every((id) => selected.has(id))
          const next = toggleAllInSet(all, selected)
          expect(selected).toEqual(snapshot)
          if (allSelected) {
            expect(next.size).toBe(0)
          } else {
            expect([...next].sort()).toEqual([...new Set(all)].sort())
          }
        },
      ),
    )
  })

  it('全选集合再切换一次得到空集，空集再切换得到全选', () => {
    fc.assert(
      fc.property(fc.uniqueArray(fc.string(), { minLength: 1 }), (all) => {
        const full = new Set(all)
        expect(toggleAllInSet(all, full).size).toBe(0)
        expect([...toggleAllInSet(all, new Set())].sort()).toEqual([...full].sort())
      }),
    )
    expect(toggleAllInSet([], new Set()).size).toBe(0)
  })
})
