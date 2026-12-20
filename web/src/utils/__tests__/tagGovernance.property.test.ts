/** 标签治理纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import {
  MERGE_SIMILARITY,
  USAGE_BUCKETS,
  bucketOf,
  buildRenamePreview,
  classifyPair,
  summarizeCategoryChange,
  summarizeUsage,
} from '../tagGovernance'

describe('tagGovernance 属性测试', () => {
  it('bucketOf：有限用量落在某个桶的闭区间内，未知/负数按 0 处理', () => {
    const usage = fc.oneof(
      fc.integer({ min: -100, max: 100_000 }),
      fc.constantFrom(
        null,
        undefined,
        Number.NaN,
        Number.POSITIVE_INFINITY,
        Number.NEGATIVE_INFINITY,
      ),
    )
    fc.assert(
      fc.property(usage, (raw) => {
        const key = bucketOf(raw)
        const bucket = USAGE_BUCKETS.find((candidate) => candidate.key === key)
        expect(bucket).toBeDefined()
        if (!bucket) throw new Error(`未知用量分桶: ${key}`)
        if (typeof raw === 'number' && Number.isFinite(raw)) {
          const normalized = Math.max(0, raw)
          expect(normalized).toBeGreaterThanOrEqual(bucket.min)
          expect(normalized).toBeLessThanOrEqual(bucket.max)
        } else {
          expect(key).toBe('zero')
        }
      }),
    )
    expect(bucketOf(-5)).toBe('zero')
    expect(bucketOf(Number.NaN)).toBe('zero')
    expect(bucketOf(undefined)).toBe('zero')
  })

  it('summarizeUsage：覆盖全部桶，分桶计数之和等于标签总数', () => {
    const tag = fc.record({
      usage_count: fc.oneof(
        fc.integer({ min: -10, max: 500 }),
        fc.constant(null),
        fc.constant(undefined),
      ),
    })
    fc.assert(
      fc.property(fc.array(tag, { maxLength: 30 }), (tags) => {
        const rows = summarizeUsage(tags)
        expect(rows.map((row) => row.key)).toEqual(USAGE_BUCKETS.map((bucket) => bucket.key))
        for (const row of rows) {
          const expected = tags.filter((item) => bucketOf(item.usage_count) === row.key).length
          expect(row.count).toBe(expected)
        }
        expect(rows.reduce((sum, row) => sum + row.count, 0)).toBe(tags.length)
      }),
    )
  })

  it('buildRenamePreview：空关键词不产生预览，否则行/计数/400/409 冲突与输入一致', () => {
    const tags = fc.array(
      fc.record({
        id: fc.integer({ min: 0, max: 1000 }),
        name: fc.string({ maxLength: 12 }),
      }),
      { maxLength: 15 },
    )
    fc.assert(
      fc.property(
        tags,
        fc.string({ maxLength: 4 }),
        fc.string({ maxLength: 4 }),
        (inputTags, find, replace) => {
          const preview = buildRenamePreview(inputTags, find, replace)
          if (!find) {
            expect(preview).toEqual({ rows: [], changedCount: 0, conflicts: [] })
            return
          }
          const expectedRows = inputTags
            .filter((tag) => tag.name.includes(find))
            .map((tag) => {
              const after = tag.name.split(find).join(replace)
              return {
                id: tag.id,
                before: tag.name,
                after,
                changed: after !== tag.name,
                empty: after.trim() === '',
              }
            })
          expect(preview.rows).toEqual(expectedRows)
          expect(preview.changedCount).toBe(
            expectedRows.filter((row) => row.changed && !row.empty).length,
          )
          const emptyCount = expectedRows.filter((row) => row.empty).length
          expect(preview.conflicts.some((item) => item.includes('空名'))).toBe(emptyCount > 0)
          if (emptyCount > 0) {
            expect(preview.conflicts[0]).toContain(`${emptyCount}`)
          }
          const nonEmptyAfters = expectedRows.filter((row) => !row.empty).map((row) => row.after)
          const hasDuplicate = new Set(nonEmptyAfters).size !== nonEmptyAfters.length
          expect(preview.conflicts.some((item) => item.includes('409'))).toBe(hasDuplicate)
          expect(preview.conflicts.length).toBeLessThanOrEqual(2)
        },
      ),
    )
  })

  it('buildRenamePreview：全局替换、空名 400、批内撞名 409 的固定样例', () => {
    expect(buildRenamePreview([{ id: 1, name: '白色白色' }], '白色', '纯白').rows[0].after).toBe(
      '纯白纯白',
    )
    expect(buildRenamePreview([{ id: 1, name: '白色' }], '白色', '').conflicts[0]).toContain('空名')
    const conflict = buildRenamePreview(
      [
        { id: 1, name: '白纯' },
        { id: 2, name: '纯白' },
      ],
      '白',
      '纯',
    )
    expect(conflict.conflicts.some((item) => item.includes('409'))).toBe(true)
  })

  it('summarizeCategoryChange：changed + unchanged 等于总数且与目标类别精确对应', () => {
    const categories = ['style', 'color', 'fit', 'material', 'design_detail']
    const tag = fc.record({ category: fc.constantFrom(...categories) })
    fc.assert(
      fc.property(
        fc.array(tag, { maxLength: 30 }),
        fc.constantFrom(...categories),
        (tags, target) => {
          const result = summarizeCategoryChange(tags, target)
          expect(result.unchanged).toBe(tags.filter((item) => item.category === target).length)
          expect(result.changed).toBe(tags.length - result.unchanged)
        },
      ),
    )
  })

  it('classifyPair：按 MERGE_SIMILARITY 阈值二分，边界值归合并', () => {
    fc.assert(
      fc.property(
        fc.double({ min: -1, max: 2, noNaN: true, noDefaultInfinity: true }),
        (similarity) => {
          expect(classifyPair(similarity)).toBe(similarity >= MERGE_SIMILARITY ? 'merge' : 'alias')
        },
      ),
    )
    expect(classifyPair(MERGE_SIMILARITY)).toBe('merge')
    expect(classifyPair(0.74)).toBe('alias')
  })
})
