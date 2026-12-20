/** 来源类型映射与筛选选项的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { SOURCE_TYPE_LABELS, buildSourceOptions, sourceLabel } from '../sourceLabel'

describe('sourceLabel 属性测试', () => {
  it('所有已知来源类型都有非空中文文案，且不与 key 相同', () => {
    const entries = Object.entries(SOURCE_TYPE_LABELS)
    expect(entries.length).toBeGreaterThan(0)
    for (const [key, label] of entries) {
      expect(label.trim().length).toBeGreaterThan(0)
      expect(label).not.toBe(key)
      expect(sourceLabel(key)).toBe(label)
    }
  })

  it('未知来源类型原样回退', () => {
    const known = new Set(Object.keys(SOURCE_TYPE_LABELS))
    fc.assert(
      fc.property(fc.string(), (raw) => {
        if (known.has(raw)) return
        expect(sourceLabel(raw)).toBe(raw)
      }),
    )
  })

  it('撞上原型链键的来源类型也回退原值，不返回函数或原型对象', () => {
    for (const key of ['valueOf', 'toString', 'constructor', '__proto__', 'hasOwnProperty']) {
      expect(sourceLabel(key)).toBe(key)
    }
  })

  it('buildSourceOptions 首项为全部项，其余与映射表一一对应', () => {
    fc.assert(
      fc.property(fc.string(), fc.string(), (allValue, allLabel) => {
        const options = buildSourceOptions(allValue, allLabel)
        expect(options[0]).toEqual({ label: allLabel, value: allValue })
        expect(options.length).toBe(Object.keys(SOURCE_TYPE_LABELS).length + 1)
        const rest = options.slice(1)
        expect(rest.map((o) => o.value)).toEqual(Object.keys(SOURCE_TYPE_LABELS))
        expect(rest.map((o) => o.label)).toEqual(Object.values(SOURCE_TYPE_LABELS))
        expect(new Set(rest.map((o) => o.value)).size).toBe(rest.length)
      }),
    )
  })
})
