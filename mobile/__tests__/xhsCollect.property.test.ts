/** 小红书采集纯逻辑（模式参数/错误四分类）的属性测试（fast-check）。 */

import fc from 'fast-check'
import {
  XHS_LIMIT_DEFAULT,
  XHS_LIMIT_MAX,
  XHS_LIMIT_MIN,
  XHS_MODE_OPTIONS,
  buildXhsFetchPayload,
  classifyXhsError,
  type XhsMode,
} from '../utils/xhsCollect'

const modes = XHS_MODE_OPTIONS.map((option) => option.key)

const cookieKeywords = ['cookie', '登录', 'login']
const riskKeywords = ['风控', '验证码', '频繁', 'captcha', '滑块', 'risk']
const envKeywords = ['spider_xhs', 'spider-xhs', 'python', 'node', '环境', '未找到', '目录', '桥接']

function expectedKind(detail: string): string {
  const text = (detail || '').toLowerCase()
  if (cookieKeywords.some((keyword) => text.includes(keyword))) return 'cookie'
  if (riskKeywords.some((keyword) => text.includes(keyword))) return 'risk'
  if (envKeywords.some((keyword) => text.includes(keyword))) return 'env'
  return 'other'
}

describe('xhsCollect 属性测试', () => {
  it('模式选项：key 唯一，只有 search 需要关键词，文案齐全、条数区间合法', () => {
    expect(new Set(modes).size).toBe(modes.length)
    for (const option of XHS_MODE_OPTIONS) {
      expect(option.needsQuery).toBe(option.key === 'search')
      expect(option.label.trim().length).toBeGreaterThan(0)
      expect(option.placeholder.trim().length).toBeGreaterThan(0)
      expect(option.hint.trim().length).toBeGreaterThan(0)
    }
    expect(XHS_LIMIT_MIN).toBeGreaterThanOrEqual(1)
    expect(XHS_LIMIT_MAX).toBeGreaterThan(XHS_LIMIT_MIN)
    expect(XHS_LIMIT_DEFAULT).toBeGreaterThanOrEqual(XHS_LIMIT_MIN)
    expect(XHS_LIMIT_DEFAULT).toBeLessThanOrEqual(XHS_LIMIT_MAX)
  })

  it('buildXhsFetchPayload：合法输入 trim 文本、按模式填 query/url、限制默认值与区间', () => {
    const textArb = fc
      .array(fc.constantFrom('a', ' ', '关键词', '\t'), { minLength: 1, maxLength: 6 })
      .map((parts) => parts.join(''))
      .filter((text) => text.trim().length > 0)
    const limitArb = fc.oneof(
      fc.constant(''),
      fc.integer({ min: XHS_LIMIT_MIN, max: XHS_LIMIT_MAX }).map(String),
      fc.integer({ min: XHS_LIMIT_MIN, max: XHS_LIMIT_MAX }).map((n) => ` ${n} `),
    )
    fc.assert(
      fc.property(fc.constantFrom(...modes), textArb, limitArb, (mode, text, limitText) => {
        const option = XHS_MODE_OPTIONS.find((item) => item.key === mode)!
        const out = buildXhsFetchPayload(mode as XhsMode, text, limitText)
        const expectedLimit =
          limitText.trim() === '' ? XHS_LIMIT_DEFAULT : Number(limitText.trim())
        expect(out).toEqual(
          option.needsQuery
            ? { mode, query: text.trim(), limit: expectedLimit }
            : { mode, url: text.trim(), limit: expectedLimit },
        )
      }),
    )
    expect(() => buildXhsFetchPayload('search', '   ', '20')).toThrow('请先填写搜索关键词')
    expect(() => buildXhsFetchPayload('note', '', '20')).toThrow('请先填写笔记链接或博主主页链接')
    for (const badLimit of ['0', '201', '1.5', 'abc', '-1', 'Infinity']) {
      expect(() => buildXhsFetchPayload('search', '通勤穿搭', badLimit)).toThrow(
        '采集条数需在 1~200 之间',
      )
    }
  })

  it('classifyXhsError：任意文本归入四类之一，按 Cookie → 风控 → 环境顺序判定', () => {
    fc.assert(
      fc.property(fc.string(), (detail) => {
        const info = classifyXhsError(detail)
        expect(['cookie', 'risk', 'env', 'other']).toContain(info.kind)
        expect(info.kind).toBe(expectedKind(detail))
        expect(info.title.trim().length).toBeGreaterThan(0)
        expect(info.hint.trim().length).toBeGreaterThan(0)
      }),
    )
    expect(classifyXhsError('Cookie 失效且触发风控')).toMatchObject({ kind: 'cookie' })
    expect(classifyXhsError('触发风控，需要验证码')).toMatchObject({ kind: 'risk' })
    expect(classifyXhsError('No module named spider_xhs')).toMatchObject({ kind: 'env' })
    expect(classifyXhsError('未知错误')).toMatchObject({ kind: 'other' })
    expect(classifyXhsError('')).toMatchObject({ kind: 'other' })
  })
})
