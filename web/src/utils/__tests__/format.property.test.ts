/**
 * 格式化纯函数的属性测试（fast-check）。
 *
 * 与示例测试互补：对任意非负字节数、任意时间、任意文本，验证输出形状、
 * 幂等与往返等不变量，而不是只枚举几个代表值。
 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import {
  formatBytes,
  formatDateTime,
  formatSize,
  formatUptime,
  normalizeModelName,
  safeJsonParse,
  shortModelLabel,
  shortenText,
} from '../format'

describe('format 属性测试', () => {
  it('formatBytes 对任意非负字节数输出合法单位且无 NaN', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 2 ** 52 }), (bytes) => {
        const out = formatBytes(bytes)
        expect(out).toMatch(/^\d+(\.\d+)? (B|KB|MB|GB|TB)$/)
        expect(out).not.toContain('NaN')
      }),
    )
  })

  it('formatBytes 0 固定为 0 B，小于 1024 保留一位小数 B', () => {
    fc.assert(
      fc.property(fc.integer({ min: 1, max: 1023 }), (bytes) => {
        expect(formatBytes(bytes)).toBe(`${bytes}.0 B`)
      }),
    )
    expect(formatBytes(0)).toBe('0 B')
  })

  it('formatSize 对任意非负字节数输出合法单位', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 2 ** 52 }), (bytes) => {
        expect(formatSize(bytes)).toMatch(/^\d+(\.\d+)? (B|KB|MB|GB)$/)
      }),
    )
  })

  it('shortenText 截断结果长度受控且保持一致前缀', () => {
    fc.assert(
      fc.property(fc.string(), fc.integer({ min: 0, max: 30 }), (text, maxLen) => {
        const trimmed = text.trim()
        const out = shortenText(text, maxLen)
        if (!trimmed || trimmed.length <= maxLen) {
          expect(out).toBe(trimmed)
        } else {
          expect(out).toBe(`${trimmed.slice(0, maxLen)}…`)
          expect(out.length).toBe(maxLen + 1)
          expect(out.startsWith(trimmed.slice(0, maxLen))).toBe(true)
        }
      }),
    )
  })

  it('safeJsonParse 对合法 JSON 与 JSON.parse 一致', () => {
    fc.assert(
      fc.property(fc.jsonValue(), (value) => {
        const raw = JSON.stringify(value)
        expect(safeJsonParse(raw, null)).toEqual(JSON.parse(raw))
      }),
    )
  })

  it('safeJsonParse 空输入与非法 JSON 返回默认值', () => {
    const fallback = { fallback: true }
    for (const raw of [null, undefined, '', '{', 'not json', '[1,']) {
      expect(safeJsonParse(raw, fallback)).toBe(fallback)
    }
  })

  it('normalizeModelName 补齐 :latest 且幂等', () => {
    fc.assert(
      fc.property(fc.string(), (name) => {
        const once = normalizeModelName(name)
        if (!name) {
          expect(once).toBe(name)
        } else if (name.includes(':')) {
          expect(once).toBe(name)
        } else {
          expect(once).toBe(`${name}:latest`)
        }
        expect(normalizeModelName(once)).toBe(once)
      }),
    )
  })

  it('shortModelLabel 截断掉全角括号说明并保持前缀', () => {
    fc.assert(
      fc.property(fc.string(), fc.string(), (name, suffix) => {
        const label = `${name}（${suffix}）`
        expect(shortModelLabel(label)).toBe(name)
        expect(shortModelLabel(name)).toBe(name.split('（')[0])
      }),
    )
  })

  it('formatUptime 对任意非负整数返回合法中文时长', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 1_000_000_000 }), (seconds) => {
        expect(formatUptime(seconds)).toMatch(/^\d+ (秒|分钟|小时|天)( \d+ (分钟|小时))?$/)
      }),
    )
    expect(formatUptime(null)).toBe('-')
    expect(formatUptime(-1)).toBe('-')
  })

  it('formatDateTime 对合法日期输出定宽格式，秒可选', () => {
    fc.assert(
      fc.property(
        fc.date({
          noInvalidDate: true,
          min: new Date(2000, 0, 1),
          max: new Date(2030, 11, 31),
        }),
        (date) => {
          expect(formatDateTime(date)).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/)
          expect(formatDateTime(date, true)).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)
          expect(formatDateTime(date.toISOString(), true).length).toBe(19)
        },
      ),
    )
    expect(formatDateTime(null)).toBe('-')
    expect(formatDateTime('not a date')).toBe('-')
  })
})
