/** 状态标签元数据纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { STATUS_BG } from '../colors'
import { aiStatusMeta, analysisStatusMeta, qualityStatusMeta, trashReasonMeta } from '../statusMeta'

const protoKeys = [
  '__proto__',
  'constructor',
  'toString',
  'valueOf',
  'hasOwnProperty',
  '__defineGetter__',
]

describe('statusMeta 属性测试', () => {
  it('aiStatusMeta：非 AI 返回 null，AI 按来源区分「AI 生成」与「疑似 AI」', () => {
    fc.assert(
      fc.property(
        fc.boolean(),
        fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined)),
        (isAi, sourceType) => {
          const out = aiStatusMeta(isAi, sourceType)
          if (!isAi) {
            expect(out).toBeNull()
            return
          }
          expect(out).not.toBeNull()
          expect(out!.label).toBe(sourceType === 'generated' ? 'AI 生成' : '疑似 AI')
          expect(out!.color).toBe('purple')
          expect(out!.bg).toBe(STATUS_BG.ai)
          expect(out!.title?.length).toBeGreaterThan(0)
        },
      ),
    )
  })

  it('analysisStatusMeta：已知状态文案固定，未知状态原样兜底且结构完整', () => {
    const known = fc.constantFrom('none', 'analyzing', 'error', 'done', 'success', null, undefined)
    const expectedKnown = new Map<string, string>([
      ['none', '尚未分析'],
      ['analyzing', '分析中...'],
      ['error', '分析失败'],
      ['done', '已分析'],
      ['success', '已分析'],
    ])
    fc.assert(
      fc.property(fc.oneof(known, fc.string()), (status) => {
        const out = analysisStatusMeta(status)
        if (status != null && expectedKnown.has(status)) {
          expect(out.label).toBe(expectedKnown.get(status))
        } else {
          expect(out.label).toBe(status || '未知')
        }
        expect(typeof out.color).toBe('string')
        expect(typeof out.bg).toBe('string')
      }),
    )
  })

  it('qualityStatusMeta：已知状态固定文案，任意键都有完整元数据', () => {
    fc.assert(
      fc.property(fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined)), (status) => {
        const out = qualityStatusMeta(status)
        if (status === 'approved' || status === 'pending' || status === 'rejected') {
          expect(typeof out.label).toBe('string')
          expect(out.label.length).toBeGreaterThan(0)
          expect(out.title).toBeTruthy()
        } else {
          expect(out).toEqual({
            label: status || '未知',
            color: 'gray',
            bg: STATUS_BG.neutral,
          })
        }
        expect(typeof out.label).toBe('string')
        expect(typeof out.color).toBe('string')
        expect(typeof out.bg).toBe('string')
      }),
    )
  })

  it('trashReasonMeta：已知原因固定文案，任意键/原型链键走兜底而非返回原型对象', () => {
    fc.assert(
      fc.property(fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined)), (reason) => {
        const out = trashReasonMeta(reason)
        if (reason && ['质量差', '重复', '不喜欢', '隐私', 'AI生成', '其他'].includes(reason)) {
          expect(out.label).toBe(reason)
        } else {
          expect(out).toEqual({
            label: reason || '未知',
            color: 'gray',
            bg: STATUS_BG.neutral,
          })
        }
        expect(typeof out.label).toBe('string')
        expect(typeof out.color).toBe('string')
        expect(typeof out.bg).toBe('string')
      }),
    )
    for (const key of protoKeys) {
      expect(qualityStatusMeta(key)).toEqual({
        label: key,
        color: 'gray',
        bg: STATUS_BG.neutral,
      })
      expect(trashReasonMeta(key)).toEqual({
        label: key,
        color: 'gray',
        bg: STATUS_BG.neutral,
      })
    }
  })
})
