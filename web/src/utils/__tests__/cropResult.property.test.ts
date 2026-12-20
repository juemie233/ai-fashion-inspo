/** 裁剪结果归一化纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { normalizeApplyResult } from '../cropResult'

describe('cropResult 属性测试', () => {
  it('任意输入都返回安全结构，字段按类型保留或回退默认值', () => {
    const candidate = fc.record({
      processed: fc.anything(),
      skipped: fc.anything(),
      duplicates: fc.anything(),
      backup_dir: fc.anything(),
      vector_task_id: fc.anything(),
    })
    fc.assert(
      fc.property(
        fc.oneof(candidate, fc.constant(null), fc.constant(undefined), fc.anything()),
        (raw) => {
          const data =
            raw !== null && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
          const out = normalizeApplyResult(raw)
          expect(out.processed).toBe(typeof data.processed === 'number' ? data.processed : 0)
          if (Array.isArray(data.skipped)) {
            expect(out.skipped).toBe(data.skipped)
          } else {
            expect(out.skipped).toEqual([])
          }
          if (Array.isArray(data.duplicates)) {
            expect(out.duplicates).toBe(data.duplicates)
          } else {
            expect(out.duplicates).toEqual([])
          }
          expect(out.backup_dir).toBe(typeof data.backup_dir === 'string' ? data.backup_dir : null)
          expect(out.vector_task_id).toBe(
            typeof data.vector_task_id === 'number' ? data.vector_task_id : null,
          )
        },
      ),
    )
  })

  it('完整结构原样保留，duplicates / skipped 数组引用透传', () => {
    const input = {
      processed: 2,
      skipped: [{ id: 'a', reason: '文件不存在' }],
      duplicates: [{ id: 'b', dup_id: 'c', reason: '内容重复' }],
      backup_dir: '/tmp/backup',
      vector_task_id: 7,
    }
    const out = normalizeApplyResult(input)
    expect(out).toEqual(input)
    expect(out.skipped).toBe(input.skipped)
    expect(out.duplicates).toBe(input.duplicates)
  })

  it('缺失/非法字段回退，避免访问 duplicates.length 崩溃', () => {
    for (const raw of [
      null,
      undefined,
      {},
      { duplicates: null, skipped: 'bad' },
      { processed: '2', backup_dir: 3, vector_task_id: '7' },
    ]) {
      const out = normalizeApplyResult(raw)
      expect(Array.isArray(out.duplicates)).toBe(true)
      expect(Array.isArray(out.skipped)).toBe(true)
      expect(out.processed).toBe(0)
      expect(out.backup_dir).toBeNull()
      expect(out.vector_task_id).toBeNull()
    }
  })
})
