/**
 * API 错误文案提取的属性测试（fast-check）。
 *
 * 任意 detail 字符串都要原样透出、空白文案要回退默认值；对象型 detail 要收敛成
 * 可读中文而不是 [object Object]；任意异常都不能让 getApiErrorMessage 抛错。
 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { getApiErrorMessage } from '../apiError'

function detailError(detail: unknown, headers?: Record<string, unknown>) {
  return { response: { data: { detail }, headers } }
}

describe('apiError 属性测试', () => {
  it('非空 detail 字符串原样透出，空白 detail 回退默认文案', () => {
    fc.assert(
      fc.property(fc.string(), fc.string({ minLength: 1 }), (detail, fallback) => {
        const msg = getApiErrorMessage(detailError(detail), fallback)
        if (detail.trim()) {
          expect(msg).toBe(detail)
        } else {
          expect(msg).toBe(fallback)
        }
      }),
    )
  })

  it('请求 ID 头部总以固定后缀追加（空值不追加）', () => {
    fc.assert(
      fc.property(
        fc.string({ minLength: 1 }).filter((s) => s.trim().length > 0),
        fc.string(),
        (detail, requestId) => {
          const headers = requestId ? { 'x-request-id': requestId } : {}
          const msg = getApiErrorMessage(detailError(detail, headers), '兜底')
          const suffix = requestId ? `（请求ID: ${requestId}）` : ''
          expect(msg.endsWith(suffix)).toBe(true)
          if (detail.trim()) {
            expect(msg).toBe(`${detail}${suffix}`)
          }
        },
      ),
    )
  })

  it('对象型 detail 合并非空字段且不输出 [object Object]', () => {
    const keys = ['error', 'message', 'msg', 'detail', 'hint'] as const
    const recordArb = fc.record({
      error: fc.string(),
      message: fc.string(),
      msg: fc.string(),
      detail: fc.string(),
      hint: fc.string(),
    })
    fc.assert(
      fc.property(recordArb, fc.boolean(), (detail, withOtherKey) => {
        const payload: Record<string, unknown> = withOtherKey
          ? { ...detail, other: '不会展示' }
          : detail
        const expected = keys.map((key) => String(payload[key] ?? '').trim()).filter(Boolean)
        const unique = [...new Set(expected)]
        const msg = getApiErrorMessage(detailError(payload), '兜底')
        expect(msg).not.toContain('[object Object]')
        if (unique.length > 0) {
          expect(msg).toBe(unique.join('；'))
        } else {
          expect(msg).toBe('兜底')
        }
      }),
    )
  })

  it('校验错误数组拼成可读中文且最多展示前 3 条', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            loc: fc.array(fc.constantFrom('body', 'query', 'field_a', 'field_b'), {
              maxLength: 3,
            }),
            msg: fc.string({ minLength: 1, maxLength: 20 }),
          }),
          { minLength: 1, maxLength: 5 },
        ),
        (items) => {
          const msg = getApiErrorMessage(detailError(items), '兜底')
          expect(msg.startsWith('请求参数校验失败')).toBe(true)
          expect(msg).not.toContain('[object Object]')
          expect(msg).not.toContain('body：')
        },
      ),
    )
  })

  it('超时错误统一转成中文超时说明', () => {
    fc.assert(
      fc.property(fc.constantFrom('ECONNABORTED', 'ETIMEDOUT'), fc.string(), (code, message) => {
        const msg = getApiErrorMessage({ code, message }, '兜底')
        expect(msg).toMatch(/^请求超时：后端可能仍在处理，请稍后重试/)
      }),
    )
  })

  it('任意异常输入都不抛错且返回非空字符串', () => {
    fc.assert(
      fc.property(fc.anything(), (error) => {
        const msg = getApiErrorMessage(error, '兜底文案')
        expect(typeof msg).toBe('string')
        expect(msg.length).toBeGreaterThan(0)
      }),
    )
  })
})
