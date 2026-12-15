/** 出图表单纯逻辑（补缺）：档位回退、尺寸上限、张数上限、默认步数与多参考图边界。
 *
 * 既有 `generateForm.test.ts` 覆盖默认表单、常规校验与 i2i 参考图；这里补它没打到的分支：
 * 缺 kind 的旧档位、空档位/无匹配档位回退、max_pixels 拦截、max_count 来自后端 limits、
 * 档位缺 defaults/max_refs 的兜底，以及「i2i 档位被当作文生图提交」的报错措辞。
 */

import {
  buildGeneratePayload,
  defaultFormState,
  firstSpecForKind,
  parseSeed,
  SIZE_PRESETS,
  specMatchesKind,
  switchKind,
  type GenerateFormState,
} from '../utils/generateForm'
import type { GenerateModelSpec } from '../services/api'

const T2I: GenerateModelSpec = {
  key: 'z_image_int8',
  label: 'Z-Image-Turbo int8',
  kind: 't2i',
  defaults: { steps: 8 },
}

const I2I: GenerateModelSpec = {
  key: 'qwen_i2i',
  label: 'Qwen 参考图改款',
  kind: 'i2i',
  max_refs: 3,
}

function form(over: Partial<GenerateFormState> = {}): GenerateFormState {
  return { ...defaultFormState([T2I]), prompt: '白色连衣裙', ...over }
}

describe('档位匹配与回退', () => {
  it('缺 kind 的旧档位按文生图处理（不能因字段缺失被当成 i2i）', () => {
    const legacy = { key: 'legacy', label: '旧档位' } as GenerateModelSpec
    expect(specMatchesKind(legacy, 't2i')).toBe(true)
    expect(specMatchesKind(legacy, 'i2i')).toBe(false)
  })

  it('firstSpecForKind 没有匹配档位时返回 null', () => {
    expect(firstSpecForKind([I2I], 't2i')).toBeNull()
    expect(firstSpecForKind([], 'i2i')).toBeNull()
  })

  it('defaultFormState：没有 t2i 档位时回退第一个档位；空列表用内置默认 key', () => {
    expect(defaultFormState([I2I])).toMatchObject({
      kind: 't2i',
      modelKey: 'qwen_i2i',
      sizeKey: 'square',
      count: 1,
      referenceIds: [],
    })
    expect(defaultFormState([])).toMatchObject({
      kind: 't2i',
      modelKey: 'z_image_int8',
      prompt: '',
    })
  })

  it('switchKind：当前选中的 key 已不在列表里时，回退到目标 kind 的第一个档位', () => {
    const state = form({ modelKey: 'removed_model', referenceIds: ['r1'] })
    const next = switchKind(state, 'i2i', [T2I, I2I])

    expect(next.kind).toBe('i2i')
    expect(next.modelKey).toBe('qwen_i2i')
    // 切到 i2i 时保留已选参考图
    expect(next.referenceIds).toEqual(['r1'])
  })

  it('switchKind：目标 kind 与当前 key 在列表里都找不到时，保留原 key（不置空）', () => {
    const state = form({ modelKey: 'removed_model', referenceIds: ['r1'] })
    const next = switchKind(state, 'i2i', [T2I])

    expect(next.kind).toBe('i2i')
    expect(next.modelKey).toBe('removed_model')
  })

  it('switchKind：列表里没有目标 kind 的档位时保留原 key，参考图不被清空', () => {
    const state = form({ referenceIds: ['r1'] })
    const next = switchKind(state, 'i2i', [T2I])

    expect(next.kind).toBe('i2i')
    expect(next.modelKey).toBe(T2I.key)
    expect(next.referenceIds).toEqual(['r1'])
  })
})

describe('buildGeneratePayload 边界', () => {
  it('选中的档位不存在：拒绝提交并提示选档位', () => {
    expect(() =>
      buildGeneratePayload(form({ modelKey: 'not_in_list' }), [T2I]),
    ).toThrow('请选择一个出图档位')
  })

  it('i2i 档位被当作文生图提交：报错说明它是参考图改款模型', () => {
    expect(() =>
      buildGeneratePayload(form({ kind: 't2i', modelKey: I2I.key }), [I2I]),
    ).toThrow('档位「Qwen 参考图改款」是参考图改款模型，请切换生成方式或换一个档位')
  })

  it('张数上限来自后端 limits；0 与 NaN 都拒绝', () => {
    expect(() => buildGeneratePayload(form({ count: 0 }), [T2I])).toThrow('张数需要在 1~4 之间')
    expect(() => buildGeneratePayload(form({ count: Number.NaN }), [T2I])).toThrow(
      '张数需要在 1~4 之间',
    )
    expect(() => buildGeneratePayload(form({ count: 3 }), [T2I], { max_count: 2 })).toThrow(
      '张数需要在 1~2 之间',
    )
    expect(buildGeneratePayload(form({ count: 2 }), [T2I], { max_count: 2 }).count).toBe(2)
  })

  it('尺寸超过后端 max_pixels：直接拒绝并指出是哪个尺寸', () => {
    const portrait = SIZE_PRESETS.find((p) => p.key === 'portrait')!
    expect(() =>
      buildGeneratePayload(form({ sizeKey: 'portrait' }), [T2I], {
        max_pixels: portrait.width * portrait.height - 1,
      }),
    ).toThrow(`尺寸 ${portrait.width}×${portrait.height} 超出后端上限，请换一个比例`)
  })

  it('未知尺寸 key 回退第一个预设（1:1），不带着未定义尺寸去提交', () => {
    const payload = buildGeneratePayload(
      form({ sizeKey: 'not-a-preset' as GenerateFormState['sizeKey'] }),
      [T2I],
    )
    expect(payload.width).toBe(1024)
    expect(payload.height).toBe(1024)
  })

  it('档位缺 defaults / max_refs：步数回退 8、cfg 省略、参考图上限回退 10', () => {
    const bare = { key: 'bare', label: '裸档位', kind: 'i2i' } as GenerateModelSpec
    const ok = buildGeneratePayload(
      {
        kind: 'i2i',
        modelKey: 'bare',
        prompt: '白色连衣裙',
        negative: '',
        sizeKey: 'square',
        count: 1,
        seedText: '',
        referenceIds: ['r1', '', 'r2'],
      },
      [bare],
    )
    expect(ok.steps).toBe(8)
    expect(ok.cfg).toBeUndefined()
    expect(ok.reference_ids).toEqual(['r1', 'r2'])
    expect(ok.negative).toBeUndefined()
    expect(ok.seed).toBe(0)

    const eleven = Array.from({ length: 11 }, (_, i) => `r${i}`)
    expect(() =>
      buildGeneratePayload(
        {
          kind: 'i2i',
          modelKey: 'bare',
          prompt: '白色连衣裙',
          negative: '',
          sizeKey: 'square',
          count: 1,
          seedText: '',
          referenceIds: eleven,
        },
        [bare],
      ),
    ).toThrow('这个档位最多 10 张参考素材')
  })
})

describe('parseSeed 补充', () => {
  it('小数向下取整、前后空白可容忍、Infinity 拒绝', () => {
    expect(parseSeed(' 42 ')).toBe(42)
    expect(parseSeed('7.9')).toBe(7)
    expect(() => parseSeed('Infinity')).toThrow('种子必须是 0 或正整数（0=随机）')
  })
})
