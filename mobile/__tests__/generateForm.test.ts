/** 出图表单纯逻辑：默认值 / 切换生成方式 / 尺寸 / 校验与请求体组装。 */

import {
  buildGeneratePayload,
  defaultFormState,
  firstSpecForKind,
  parseSeed,
  SIZE_PRESETS,
  specMatchesKind,
  switchKind,
} from '../utils/generateForm'
import type { GenerateModelSpec } from '../services/api'

const MODELS: GenerateModelSpec[] = [
  {
    key: 'z_image_int8',
    label: 'Z-Image-Turbo int8（快，1024² 约 6 秒）',
    kind: 't2i',
    defaults: { steps: 8, cfg: 1 },
  },
  {
    key: 'qwen_2_1_i2i',
    label: 'Qwen 图生图（参考图改款）',
    kind: 'i2i',
    defaults: { steps: 6, cfg: 1 },
    max_refs: 3,
    requires_upload: true,
  },
  {
    key: 'seedream_5_0_flash',
    label: '豆包 Seedream 5.0 Flash（云端）',
    kind: 't2i',
    defaults: { steps: 4 },
    provider: 'ark',
    cost_per_image_cny: 0.12,
  },
]

const LIMITS = { max_count: 4, max_pixels: 1024 * 1024, max_steps: 50 }

describe('默认表单与档位匹配', () => {
  it('默认选文生图 + 第一个文生图档位 + 1:1 + 1 张', () => {
    const form = defaultFormState(MODELS)
    expect(form.kind).toBe('t2i')
    expect(form.modelKey).toBe('z_image_int8')
    expect(form.sizeKey).toBe('square')
    expect(form.count).toBe(1)
    expect(form.referenceIds).toEqual([])
  })

  it('specMatchesKind：i2i 档位不能当文生图用', () => {
    expect(specMatchesKind(MODELS[0], 't2i')).toBe(true)
    expect(specMatchesKind(MODELS[1], 't2i')).toBe(false)
    expect(firstSpecForKind(MODELS, 'i2i')?.key).toBe('qwen_2_1_i2i')
  })

  it('切到参考图改款时自动换档位并保留参考图；切回文生图清空参考图', () => {
    let form = { ...defaultFormState(MODELS), referenceIds: ['ins-1'] }
    form = switchKind(form, 'i2i', MODELS)
    expect(form.modelKey).toBe('qwen_2_1_i2i')
    expect(form.referenceIds).toEqual(['ins-1'])

    form = switchKind(form, 't2i', MODELS)
    expect(form.modelKey).toBe('z_image_int8')
    expect(form.referenceIds).toEqual([])
  })

  it('切换后当前档位本来就匹配时保留用户选择', () => {
    const form = { ...defaultFormState(MODELS), modelKey: 'seedream_5_0_flash' }
    const next = switchKind(form, 't2i', MODELS)
    expect(next.modelKey).toBe('seedream_5_0_flash')
  })
})

describe('尺寸与种子', () => {
  it('三档预设都是 1024² 附近、单张不超过后端 max_pixels', () => {
    expect(SIZE_PRESETS).toHaveLength(3)
    for (const preset of SIZE_PRESETS) {
      expect(preset.width * preset.height).toBeLessThanOrEqual(1024 * 1024)
    }
  })

  it('seed：空 → 0（随机）；数字 → 原样；负数/非数字 → 中文报错', () => {
    expect(parseSeed('')).toBe(0)
    expect(parseSeed('   ')).toBe(0)
    expect(parseSeed('12345')).toBe(12345)
    expect(() => parseSeed('-1')).toThrow('正整数')
    expect(() => parseSeed('abc')).toThrow('正整数')
  })
})

describe('buildGeneratePayload', () => {
  const base = { ...defaultFormState(MODELS), prompt: '米色风衣，全身照' }

  it('组装默认请求：kind/尺寸/步数来自档位默认值', () => {
    const payload = buildGeneratePayload(base, MODELS, LIMITS)
    expect(payload).toEqual({
      kind: 't2i',
      prompt: '米色风衣，全身照',
      negative: undefined,
      width: 1024,
      height: 1024,
      steps: 8,
      cfg: 1,
      seed: 0,
      count: 1,
      model_key: 'z_image_int8',
      reference_ids: undefined,
    })
  })

  it('描述为空/超长直接拒绝', () => {
    expect(() => buildGeneratePayload({ ...base, prompt: '   ' }, MODELS, LIMITS)).toThrow(
      '请先写下想要的画面',
    )
    expect(() =>
      buildGeneratePayload({ ...base, prompt: 'x'.repeat(2001) }, MODELS, LIMITS),
    ).toThrow('上限 2000 字')
  })

  it('档位与生成方式不符：说清楚该改哪边', () => {
    expect(() =>
      buildGeneratePayload({ ...base, kind: 'i2i' }, MODELS, LIMITS),
    ).toThrow('请切换生成方式或换一个档位')
  })

  it('张数超限拒绝', () => {
    expect(() => buildGeneratePayload({ ...base, count: 5 }, MODELS, LIMITS)).toThrow('1~4')
    expect(() => buildGeneratePayload({ ...base, count: 0 }, MODELS, LIMITS)).toThrow('1~4')
  })

  it('文生图带参考图拒绝（不静默丢弃）', () => {
    expect(() =>
      buildGeneratePayload({ ...base, referenceIds: ['ins-1'] }, MODELS, LIMITS),
    ).toThrow('文生图不接受参考素材')
  })

  it('参考图改款：缺参考图拒绝；超过档位 max_refs 拒绝；正常时带上 id', () => {
    const i2i = {
      ...base,
      kind: 'i2i' as const,
      modelKey: 'qwen_2_1_i2i',
    }
    expect(() => buildGeneratePayload(i2i, MODELS, LIMITS)).toThrow('至少 1 张参考素材')
    expect(() =>
      buildGeneratePayload({ ...i2i, referenceIds: ['a', 'b', 'c', 'd'] }, MODELS, LIMITS),
    ).toThrow('最多 3 张')
    const payload = buildGeneratePayload({ ...i2i, referenceIds: ['a', 'b'] }, MODELS, LIMITS)
    expect(payload.kind).toBe('i2i')
    expect(payload.reference_ids).toEqual(['a', 'b'])
  })

  it('负向描述会 trim 后传入，空白则省略', () => {
    expect(buildGeneratePayload({ ...base, negative: '  ' }, MODELS, LIMITS).negative).toBeUndefined()
    expect(buildGeneratePayload({ ...base, negative: ' 模糊 ' }, MODELS, LIMITS).negative).toBe('模糊')
  })
})
