/** f2 采集错误归类纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { classifyF2Error, describeF2Error, f2ErrorDetail } from '../utils/f2Errors'

const ENV_KEYWORDS = [
  'no module',
  'modulenotfound',
  '未找到 f2',
  'f2 未安装',
  '没有找到 f2',
  'configmanager',
]
const RATE_KEYWORDS = ['风控', '403', '频繁', '验证码']

function expectedKind(detail: string): string {
  const text = (detail || '').toLowerCase()
  if (!text) return 'other'
  if (text.includes('cookie') || text.includes('登录') || text.includes('未登录')) {
    return 'cookie'
  }
  if (ENV_KEYWORDS.some((keyword) => text.includes(keyword))) return 'env'
  if (RATE_KEYWORDS.some((keyword) => text.includes(keyword))) return 'rate_limit'
  return 'other'
}

describe('f2Errors 属性测试', () => {
  it('classifyF2Error：任意文本都归入四类之一，且保持 Cookie 优先顺序', () => {
    fc.assert(
      fc.property(fc.string(), (detail) => {
        const kind = classifyF2Error(detail)
        expect(['cookie', 'rate_limit', 'env', 'other']).toContain(kind)
        expect(kind).toBe(expectedKind(detail))
      }),
    )
    expect(classifyF2Error('No module named f2 且 Cookie 失效')).toBe('cookie')
    expect(classifyF2Error('No module named f2')).toBe('env')
    expect(classifyF2Error('触发风控 403，请稍后重试')).toBe('rate_limit')
    expect(classifyF2Error('')).toBe('other')
    expect(classifyF2Error('完全陌生的问题')).toBe('other')
  })

  it('describeF2Error：任意错误输入都不抛错，kind/原文/标题/提示齐全', () => {
    const error = fc.oneof(
      fc.string(),
      fc.constant(null),
      fc.constant(undefined),
      fc.integer(),
      fc.boolean(),
      fc.record({ message: fc.string() }),
      fc.record({
        response: fc.record({
          data: fc.record({ detail: fc.string() }),
        }),
      }),
      fc.record({
        response: fc.record({
          data: fc.record({
            detail: fc.array(fc.record({ msg: fc.string() }), { maxLength: 3 }),
          }),
        }),
      }),
    )
    fc.assert(
      fc.property(error, (raw) => {
        const info = describeF2Error(raw)
        expect(['cookie', 'rate_limit', 'env', 'other']).toContain(info.kind)
        expect(info.kind).toBe(expectedKind(f2ErrorDetail(raw)))
        expect(typeof info.raw).toBe('string')
        expect(info.raw).toBe(f2ErrorDetail(raw))
        expect(info.title.length).toBeGreaterThan(0)
        expect(info.hint.length).toBeGreaterThan(0)
      }),
    )
  })

  it('describeF2Error：按归类返回对应标题，数组 detail 拼接后参与归类', () => {
    expect(
      describeF2Error({
        response: { data: { detail: '登录失效，请重新登录' } },
      }).kind,
    ).toBe('cookie')
    expect(
      describeF2Error({
        response: { data: { detail: [{ msg: 'No module named f2' }] } },
      }).kind,
    ).toBe('env')
    expect(describeF2Error({ message: '接口 403 风控' }).title).toContain('风控')
    expect(describeF2Error(null).kind).toBe('other')
    expect(f2ErrorDetail({ response: { data: { detail: '  原文  ' } } })).toBe('原文')
  })
})
