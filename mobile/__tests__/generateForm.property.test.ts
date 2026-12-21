/** 出图表单纯逻辑（档位匹配/切换/seed/提交校验）的属性测试（fast-check）。 */

import fc from 'fast-check'
import type { GenerateModelSpec } from '../services/api'
import {
  SIZE_PRESETS,
  buildGeneratePayload,
  defaultFormState,
  firstSpecForKind,
  parseSeed,
  specMatchesKind,
  switchKind,
  type GenerateFormState,
  type SizePresetKey,
} from '../utils/generateForm'

const specArb = fc
  .record({
    key: fc.string({ minLength: 1, maxLength: 6 }),
    label: fc.string({ maxLength: 6 }),
    kind: fc.constantFrom('t2i', 'i2i', 'other'),
    defaults: fc.oneof(
      fc.record({
        steps: fc.oneof(fc.integer({ min: 1, max: 30 }), fc.constant(undefined)),
        cfg: fc.oneof(
          fc.double({ min: 0, max: 20, noNaN: true, noDefaultInfinity: true }),
          fc.constant(undefined),
        ),
      }),
      fc.constant(undefined),
    ),
    max_refs: fc.oneof(fc.integer({ min: 1, max: 5 }), fc.constant(null)),
  })
  .map((raw) => raw as GenerateModelSpec)

const stateArb = fc
  .record({
    kind: fc.constantFrom('t2i' as const, 'i2i' as const),
    modelKey: fc.string({ minLength: 1, maxLength: 6 }),
    prompt: fc.string({ maxLength: 8 }),
    negative: fc.string({ maxLength: 8 }),
    sizeKey: fc.constantFrom(...SIZE_PRESETS.map((preset) => preset.key)),
    count: fc.integer({ min: 1, max: 4 }),
    seedText: fc.oneof(fc.constant(''), fc.integer({ min: 0, max: 10000 }).map(String)),
    referenceIds: fc.array(fc.string({ minLength: 1, maxLength: 4 }), { maxLength: 3 }),
  })
  .map((raw) => raw as GenerateFormState)

const presetByKey = new Map(SIZE_PRESETS.map((preset) => [preset.key, preset]))

describe('generateForm 属性测试', () => {
  it('specMatchesKind / firstSpecForKind：缺 kind 按 t2i 处理，取第一个匹配档位', () => {
    fc.assert(
      fc.property(fc.array(specArb, { maxLength: 5 }), fc.constantFrom('t2i', 'i2i'), (items, kind) => {
        for (const spec of items) {
          expect(specMatchesKind(spec, kind)).toBe((spec.kind || 't2i') === kind)
        }
        expect(firstSpecForKind(items, kind)).toEqual(
          items.find((spec) => specMatchesKind(spec, kind)) ?? null,
        )
      }),
    )
  })

  it('defaultFormState：默认文生图 + 首个 t2i 档位（无则首个档位/内置 key）+ 1:1 + 1 张', () => {
    fc.assert(
      fc.property(fc.array(specArb, { maxLength: 5 }), (items) => {
        const spec = firstSpecForKind(items, 't2i') ?? items[0] ?? null
        expect(defaultFormState(items)).toEqual({
          kind: 't2i',
          modelKey: spec?.key ?? 'z_image_int8',
          prompt: '',
          negative: '',
          sizeKey: 'square',
          count: 1,
          seedText: '',
          referenceIds: [],
        })
      }),
    )
  })

  it('switchKind：当前档位匹配则保留；否则回退目标首个档位，t2i 清空参考图且不改入参', () => {
    fc.assert(
      fc.property(
        stateArb,
        fc.constantFrom('t2i' as const, 'i2i' as const),
        fc.array(specArb, { maxLength: 5 }),
        (state, kind, items) => {
          const snapshot = { ...state, referenceIds: [...state.referenceIds] }
          const current = items.find((spec) => spec.key === state.modelKey)
          let expected: GenerateFormState
          if (current && specMatchesKind(current, kind)) {
            expected = { ...state, kind }
          } else {
            const fallback =
              firstSpecForKind(items, kind) ??
              items.find((spec) => spec.key === state.modelKey) ??
              null
            expected = {
              ...state,
              kind,
              modelKey: fallback?.key ?? state.modelKey,
              referenceIds: kind === 't2i' ? [] : state.referenceIds,
            }
          }
          expect(switchKind(state, kind, items)).toEqual(expected)
          expect(state).toEqual(snapshot)
        },
      ),
    )
  })

  it('parseSeed：空串/0 为随机，非负有限数字向下取整，非法/负数抛中文错误', () => {
    const seedInput = fc.oneof(
      fc.constant(''),
      fc.constant('   '),
      fc.integer({ min: 0, max: 10000 }).map(String),
      fc.integer({ min: 0, max: 10000 }).map((n) => ` ${n} `),
      fc.integer({ min: 0, max: 1000 }).map((n) => `${n}.9`),
      fc.constantFrom('abc', '-1', '-0.5', 'Infinity', 'NaN', '1e3'),
    )
    fc.assert(
      fc.property(seedInput, (seedText) => {
        const text = (seedText || '').trim()
        if (text === '') {
          expect(parseSeed(seedText)).toBe(0)
          return
        }
        const value = Number(text)
        if (!Number.isFinite(value) || value < 0) {
          expect(() => parseSeed(seedText)).toThrow('种子必须是 0 或正整数（0=随机）')
        } else {
          expect(parseSeed(seedText)).toBe(Math.floor(value))
        }
      }),
    )
  })

  it('buildGeneratePayload：合法状态产出与档位/尺寸/参考图规则一致的请求体', () => {
    const caseArb = fc.record({
      kind: fc.constantFrom('t2i' as const, 'i2i' as const),
      prompt: fc.constantFrom('白色连衣裙', '  法式穿搭  ', '通勤风'),
      negative: fc.string({ maxLength: 8 }),
      steps: fc.oneof(fc.integer({ min: 1, max: 30 }), fc.constant(null)),
      cfg: fc.oneof(
        fc.double({ min: 0, max: 20, noNaN: true, noDefaultInfinity: true }),
        fc.constant(null),
      ),
      sizeKey: fc.constantFrom(...SIZE_PRESETS.map((preset) => preset.key)),
      count: fc.integer({ min: 1, max: 4 }),
      seedText: fc.oneof(fc.constant(''), fc.integer({ min: 0, max: 10000 }).map(String)),
      refs: fc.array(fc.string({ minLength: 1, maxLength: 4 }), { maxLength: 4 }),
    })
    fc.assert(
      fc.property(caseArb, (input) => {
        const refs =
          input.kind === 'i2i' ? (input.refs.length > 0 ? input.refs : ['ref-default']) : []
        const spec = {
          key: 'model-1',
          label: '测试档位',
          kind: input.kind,
          defaults: {
            steps: input.steps ?? undefined,
            cfg: input.cfg ?? undefined,
          },
          max_refs: 4,
        } as GenerateModelSpec
        const state: GenerateFormState = {
          kind: input.kind,
          modelKey: spec.key,
          prompt: input.prompt,
          negative: input.negative,
          sizeKey: input.sizeKey as SizePresetKey,
          count: input.count,
          seedText: input.seedText,
          referenceIds: refs,
        }
        const preset = presetByKey.get(state.sizeKey)!
        expect(buildGeneratePayload(state, [spec])).toEqual({
          kind: input.kind,
          prompt: input.prompt.trim(),
          negative: input.negative.trim() || undefined,
          width: preset.width,
          height: preset.height,
          steps: input.steps ?? 8,
          cfg: input.cfg ?? undefined,
          seed: parseSeed(input.seedText),
          count: input.count,
          model_key: spec.key,
          reference_ids: refs.length > 0 ? refs : undefined,
        })
      }),
    )
  })

  it('buildGeneratePayload：空描述/超长描述/档位缺失/方式不匹配/张数/参考图/尺寸越界都抛中文错误', () => {
    const t2i: GenerateModelSpec = {
      key: 'z_image_int8',
      label: '文生图',
      kind: 't2i',
      defaults: { steps: 8 },
    }
    const i2i: GenerateModelSpec = {
      key: 'qwen_i2i',
      label: '参考图改款',
      kind: 'i2i',
      max_refs: 2,
    }
    const base: GenerateFormState = {
      ...defaultFormState([t2i, i2i]),
      prompt: '白色连衣裙',
    }
    expect(() => buildGeneratePayload({ ...base, prompt: '   ' }, [t2i])).toThrow(
      '请先写下想要的画面',
    )
    expect(() => buildGeneratePayload({ ...base, prompt: 'x'.repeat(2001) }, [t2i])).toThrow(
      '描述太长了（上限 2000 字）',
    )
    expect(() => buildGeneratePayload({ ...base, modelKey: 'missing' }, [t2i])).toThrow(
      '请选择一个出图档位',
    )
    expect(() => buildGeneratePayload({ ...base, kind: 'i2i' }, [t2i])).toThrow(
      '请切换生成方式或换一个档位',
    )
    expect(() => buildGeneratePayload({ ...base, count: 0 }, [t2i])).toThrow(
      '张数需要在 1~4 之间',
    )
    expect(() => buildGeneratePayload({ ...base, referenceIds: ['r1'] }, [t2i])).toThrow(
      '文生图不接受参考素材',
    )
    const i2iBase: GenerateFormState = {
      ...base,
      kind: 'i2i',
      modelKey: i2i.key,
      referenceIds: [],
    }
    expect(() => buildGeneratePayload(i2iBase, [t2i, i2i])).toThrow(
      '参考图改款需要至少 1 张参考素材',
    )
    expect(() =>
      buildGeneratePayload({ ...i2iBase, referenceIds: ['a', 'b', 'c'] }, [t2i, i2i]),
    ).toThrow('这个档位最多 2 张参考素材')
    expect(() =>
      buildGeneratePayload(base, [t2i], { max_pixels: 1 }),
    ).toThrow('超出后端上限')
    expect(() =>
      buildGeneratePayload({ ...base, seedText: 'abc' }, [t2i]),
    ).toThrow('种子必须是 0 或正整数（0=随机）')
  })
})
