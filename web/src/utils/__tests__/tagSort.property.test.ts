/** 标签展示排序的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { sortAnalysisTags, type SortableTag } from '../tagSort'

const tagArb = fc.record({
  name: fc.constantFrom('甜美', '袜子', '鞋子', '白色', '露脸', '未知名字', '风'),
  category: fc.constantFrom(
    'style',
    'atmosphere',
    'expression',
    'color',
    'fit',
    'item_type',
    'item_feature',
    'action',
    'design_detail',
    'attribute',
    'free',
    'unknown_category',
  ),
})

describe('tagSort 属性测试', () => {
  it('排序不修改入参、输出是原数组的排列且幂等', () => {
    fc.assert(
      fc.property(fc.array(tagArb, { maxLength: 20 }), (tags) => {
        const snapshot = tags.map((t) => ({ ...t }))
        const sorted = sortAnalysisTags(tags)
        expect(tags).toEqual(snapshot)
        expect(sorted.length).toBe(tags.length)
        const key = (tag: SortableTag) => `${tag.category}\u0000${tag.name}`
        expect(sorted.map(key).sort()).toEqual(tags.map(key).sort())
        expect(sortAnalysisTags(sorted)).toEqual(sorted)
      }),
    )
  })

  it('袜类标签排在鞋类之前，且袜/鞋类排在颜色与未知类别之前', () => {
    fc.assert(
      fc.property(fc.array(tagArb, { maxLength: 20 }), (tags) => {
        const sorted = sortAnalysisTags(tags)
        const indexOfFirst = (predicate: (t: SortableTag) => boolean) => sorted.findIndex(predicate)
        const sock = indexOfFirst((t) => t.name.includes('袜'))
        const shoe = indexOfFirst((t) => t.name.includes('鞋'))
        if (sock >= 0 && shoe >= 0) expect(sock).toBeLessThan(shoe)
        const special = indexOfFirst((t) => t.name.includes('袜') || t.name.includes('鞋'))
        const lowPriority = indexOfFirst(
          (t) =>
            !t.name.includes('袜') &&
            !t.name.includes('鞋') &&
            (t.category === 'color' ||
              t.category === 'attribute' ||
              t.category === 'unknown_category'),
        )
        if (special >= 0 && lowPriority >= 0) {
          expect(special).toBeLessThan(lowPriority)
        }
      }),
    )
  })

  it('同优先级内保持原有相对顺序', () => {
    const tags: SortableTag[] = [
      { name: '甲', category: 'unknown_category' },
      { name: '乙', category: 'unknown_category' },
      { name: '丙', category: 'unknown_category' },
    ]
    expect(sortAnalysisTags(tags)).toEqual(tags)
    expect(sortAnalysisTags([])).toEqual([])
  })
})
