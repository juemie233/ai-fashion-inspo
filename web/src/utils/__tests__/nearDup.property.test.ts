/** 近似重复组决策纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import type { NearDuplicateFile, NearDuplicateGroup } from '@/api/admin'
import {
  collectIdsToDelete,
  collectIdsToDeleteByKeeper,
  dropSubmittedFiles,
  nearDupDecisionLabel,
  nearDupGroupKey,
  nearDupScopeLabel,
  type DupDecision,
} from '../nearDup'

const fileArb = fc.record({
  id: fc.string({ minLength: 1, maxLength: 12 }),
  file_path: fc.string(),
  thumbnail_path: fc.option(fc.string(), { nil: null }),
  is_favorite: fc.boolean(),
  created_at: fc.option(fc.string(), { nil: null }),
  size_bytes: fc.integer({ min: 0, max: 1_000_000 }),
  score: fc.float(),
  distance: fc.integer({ min: 0, max: 64 }),
}) as fc.Arbitrary<NearDuplicateFile>

const groupArb = fc
  .record({
    rep_phash: fc.string(),
    files: fc.uniqueArray(fileArb, {
      minLength: 0,
      maxLength: 6,
      selector: (file) => file.id,
    }),
    keeper_id: fc.string(),
    wasted_bytes: fc.integer({ min: 0 }),
  })
  .map((group) => group as NearDuplicateGroup)

describe('nearDup 属性测试', () => {
  it('collectIdsToDelete 的删留决策与组内文件一致', () => {
    fc.assert(
      fc.property(
        groupArb,
        fc.constantFrom<DupDecision>('keep-left', 'keep-right', 'skip', 'delete-both'),
        (group, decision) => {
          const ids = group.files.map((f) => f.id)
          const removed = collectIdsToDelete(group, decision)
          expect(new Set(removed).size).toBe(removed.length)
          expect(removed.every((id) => ids.includes(id))).toBe(true)
          if (decision === 'skip') {
            expect(removed).toEqual([])
          } else if (decision === 'keep-left') {
            expect(removed).toEqual(ids.slice(1))
            expect(removed.includes(ids[0])).toBe(false)
          } else if (decision === 'keep-right') {
            const right = ids[1]
            expect(removed.includes(right)).toBe(false)
            expect(removed).toEqual(ids.filter((id) => id !== right))
          } else {
            expect(removed).toEqual(ids.slice(0, 2))
          }
        },
      ),
    )
  })

  it('collectIdsToDeleteByKeeper 保留指定素材、其余全删', () => {
    fc.assert(
      fc.property(groupArb, fc.string(), (group, keeperId) => {
        const removed = collectIdsToDeleteByKeeper(group, keeperId)
        expect(removed.includes(keeperId)).toBe(false)
        const expected = group.files.map((f) => f.id).filter((id) => id !== keeperId)
        expect(removed).toEqual(expected)
      }),
    )
  })

  it('dropSubmittedFiles 不留下不足 2 张的组且清除已删素材', () => {
    fc.assert(
      fc.property(
        fc.array(groupArb, { maxLength: 8 }),
        fc.array(fc.string({ minLength: 1, maxLength: 12 }), { maxLength: 12 }),
        (groups, deletedList) => {
          const deleted = new Set(deletedList)
          const out = dropSubmittedFiles(groups, deleted)
          if (deleted.size === 0) {
            expect(out).toBe(groups)
            return
          }
          expect(out.every((group) => group.files.length >= 2)).toBe(true)
          expect(out.length).toBeLessThanOrEqual(groups.length)
          for (const group of out) {
            expect(group.files.every((f) => !deleted.has(f.id))).toBe(true)
            expect(
              groups.some(
                (g) =>
                  g.rep_phash === group.rep_phash &&
                  g.keeper_id === group.keeper_id &&
                  g.files.some((f) => f.id === group.files[0]?.id),
              ),
            ).toBe(true)
          }
        },
      ),
    )
  })

  it('nearDupGroupKey 与组内文件顺序无关，只由 keeper 与 ID 集合决定', () => {
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.string({ minLength: 1, maxLength: 8 })),
        fc.string(),
        (idsList, keeperId) => {
          const files = idsList.map((id) => ({ id }) as NearDuplicateFile)
          const a = { keeper_id: keeperId, files } as NearDuplicateGroup
          const b = {
            keeper_id: keeperId,
            files: [...files].reverse(),
          } as NearDuplicateGroup
          const key = nearDupGroupKey(a)
          expect(key).toBe(nearDupGroupKey(b))
          expect(key.startsWith(`${keeperId}:`)).toBe(true)
        },
      ),
    )
  })

  it('nearDupScopeLabel 按 missing / limit / truncated 分三种口径', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 10000 }),
        fc.integer({ min: 0, max: 10000 }),
        fc.boolean(),
        fc.integer({ min: 0, max: 10000 }),
        (scanned, total, truncated, limit) => {
          const withMissing = nearDupScopeLabel({ scanned, total, truncated, missing: 3 }, limit)
          expect(withMissing).toMatch(/^已扫描已缓存的 \d+ 张/)
          const noMissing = nearDupScopeLabel({ scanned, total, truncated, missing: 0 }, limit)
          if (limit > 0 || truncated) {
            expect(noMissing).toBe(`随机扫描 ${scanned} / ${total} 张`)
          } else {
            expect(noMissing).toBe(`全库扫描 ${scanned} 张`)
          }
        },
      ),
    )
  })

  it('nearDupDecisionLabel 对三种交互决策返回非空中文', () => {
    for (const decision of ['keep-left', 'keep-right', 'skip'] as DupDecision[]) {
      expect(nearDupDecisionLabel(decision).length).toBeGreaterThan(0)
    }
  })
})
