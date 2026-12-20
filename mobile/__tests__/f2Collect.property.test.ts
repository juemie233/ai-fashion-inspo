/** f2 收藏夹清单归一与导入参数拼装的属性测试（fast-check）。 */

import fc from 'fast-check'
import { buildImportParams, normalizeCollects } from '../utils/f2Collect'

describe('f2Collect 属性测试', () => {
  it('normalizeCollects：任意输入都返回安全结构且数值有限', () => {
    fc.assert(
      fc.property(fc.anything(), (raw) => {
        const out = normalizeCollects(raw)
        expect(Array.isArray(out.folders)).toBe(true)
        for (const folder of out.folders) {
          expect(typeof folder.id).toBe('string')
          expect(folder.id).not.toBe('')
          expect(typeof folder.name).toBe('string')
          expect(typeof folder.total).toBe('number')
          expect(Number.isFinite(folder.total)).toBe(true)
        }
        expect(typeof out.total_folders).toBe('number')
        expect(typeof out.total_works).toBe('number')
        expect(out.cookie_source === null || typeof out.cookie_source === 'string').toBe(true)
      }),
    )
  })

  it('normalizeCollects：保留有效收藏夹，id 为空被过滤，total 缺失由夹数/求和回退', () => {
    const raw = fc.record({
      folders: fc.array(
        fc.record({
          id: fc.string(),
          name: fc.string(),
          total: fc.option(fc.integer({ min: 0, max: 100 }), { nil: null }),
        }),
        { maxLength: 5 },
      ),
      total_folders: fc.option(fc.integer({ min: 0, max: 100 }), { nil: null }),
      total_works: fc.option(fc.integer({ min: 0, max: 100 }), { nil: null }),
      cookie_source: fc.option(fc.string(), { nil: null }),
    })
    fc.assert(
      fc.property(raw, (input) => {
        const expectedFolders = input.folders
          .filter((folder) => folder.id !== '')
          .map((folder) => ({
            id: folder.id,
            name: folder.name,
            total: folder.total ?? 0,
          }))
        const summed = expectedFolders.reduce((sum, folder) => sum + folder.total, 0)
        const out = normalizeCollects(input)
        expect(out.folders).toEqual(expectedFolders)
        expect(out.total_folders).toBe(input.total_folders ?? expectedFolders.length)
        expect(out.total_works).toBe(input.total_works ?? summed)
        expect(out.cookie_source).toBe(input.cookie_source)
      }),
    )
    // 空串/null 不能被 Number() 误当成明确的 0
    const normalized = normalizeCollects({
      folders: [{ id: 'a', name: 'A', total: '' }],
      total_folders: null,
      total_works: '',
      cookie_source: 123,
    })
    expect(normalized).toEqual({
      folders: [{ id: 'a', name: 'A', total: 0 }],
      total_folders: 1,
      total_works: 0,
      cookie_source: null,
    })
  })

  it('buildImportParams：逗号串拼接、trim 过滤空项，空选择抛错', () => {
    const ids = fc.array(
      fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined)),
      { maxLength: 10 },
    )
    fc.assert(
      fc.property(ids, (rawIds) => {
        const valid = rawIds
          .map((id) => String(id ?? '').trim())
          .filter((id) => id !== '')
        if (valid.length === 0) {
          expect(() => buildImportParams(rawIds as unknown as string[])).toThrow(
            '请至少选择一个收藏夹',
          )
          return
        }
        const out = buildImportParams(rawIds as unknown as string[])
        expect(out).toEqual({
          mode: 'collection',
          collect_ids: valid.join(','),
          fetch: true,
        })
        expect(out.collect_ids).not.toContain('collect_ids[]')
      }),
    )
    expect(buildImportParams([' a ', '', 'b'])).toEqual({
      mode: 'collection',
      collect_ids: 'a,b',
      fetch: true,
    })
    expect(() => buildImportParams([])).toThrow('请至少选择一个收藏夹')
    expect(() => buildImportParams(['  '])).toThrow('请至少选择一个收藏夹')
  })
})
