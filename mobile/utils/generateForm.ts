/** 出图表单的纯逻辑：默认值、尺寸预设、提交前校验（便于单测，页面只管渲染）。
 *
 * 校验规则与后端 `creation_service.create_run` 对齐——尤其是**档位与生成方式必须一致**
 * （拿 i2i 编辑模板跑 t2i 会缺参考图直接 500）和**文生图不能带参考图**（后端显式 400，
 * 静默丢弃会让用户以为「按这张参考图生成」，实际是从零画的）。前端先拦一遍给出中文原因。
 */

import type { GenerateModelSpec, GenerateLimits, GenerateRunInput } from '../services/api'

/** 尺寸预设（都是 1024² 附近的 1:1 与常见竖/横构图，单张都在 max_pixels 内） */
export const SIZE_PRESETS = [
  { key: 'square', label: '1:1 方图', width: 1024, height: 1024 },
  { key: 'portrait', label: '3:4 竖图', width: 896, height: 1152 },
  { key: 'landscape', label: '4:3 横图', width: 1152, height: 896 },
] as const

export type SizePresetKey = (typeof SIZE_PRESETS)[number]['key']

/** 表单状态（受控组件的值；prompt 不 trim，用户输入空格也保留到提交前） */
export interface GenerateFormState {
  kind: 't2i' | 'i2i'
  modelKey: string
  prompt: string
  negative: string
  sizeKey: SizePresetKey
  count: number
  seedText: string
  /** i2i 的参考素材 id 列表 */
  referenceIds: string[]
}

/** 某档位是否可用于当前生成方式 */
export function specMatchesKind(spec: GenerateModelSpec, kind: 't2i' | 'i2i'): boolean {
  return (spec.kind || 't2i') === kind
}

/** 取该生成方式下的第一个档位（默认选中项） */
export function firstSpecForKind(
  items: GenerateModelSpec[],
  kind: 't2i' | 'i2i',
): GenerateModelSpec | null {
  return items.find((spec) => specMatchesKind(spec, kind)) ?? null
}

/** 默认表单：文生图 + 第一个文生图档位 + 1:1 + 1 张 */
export function defaultFormState(items: GenerateModelSpec[]): GenerateFormState {
  const spec = firstSpecForKind(items, 't2i') ?? items[0] ?? null
  return {
    kind: 't2i',
    modelKey: spec?.key ?? 'z_image_int8',
    prompt: '',
    negative: '',
    sizeKey: 'square',
    count: 1,
    seedText: '',
    referenceIds: [],
  }
}

/** 切换生成方式时同步换到对应档位（否则会一直带着不匹配的 model_key 提交） */
export function switchKind(
  state: GenerateFormState,
  kind: 't2i' | 'i2i',
  items: GenerateModelSpec[],
): GenerateFormState {
  const current = items.find((spec) => spec.key === state.modelKey)
  // 当前档位本来就匹配：只改 kind，保留选择
  if (current && specMatchesKind(current, kind)) return { ...state, kind }
  const fallback = firstSpecForKind(items, kind) ?? items.find((s) => s.key === state.modelKey) ?? null
  return {
    ...state,
    kind,
    modelKey: fallback?.key ?? state.modelKey,
    // 切到文生图时清掉参考图；切到 i2i 时保留（有就保留，没有让用户去选）
    referenceIds: kind === 't2i' ? [] : state.referenceIds,
  }
}

/** 解析 seed：空串/0 → 随机（0）；非数字或负数 → 抛中文错误 */
export function parseSeed(seedText: string): number {
  const text = (seedText || '').trim()
  if (text === '') return 0
  const value = Number(text)
  if (!Number.isFinite(value) || value < 0) throw new Error('种子必须是 0 或正整数（0=随机）')
  return Math.floor(value)
}

/** 提交前校验并组装请求体；不合法时抛中文 Error（页面直接把 message 给用户看） */
export function buildGeneratePayload(
  state: GenerateFormState,
  items: GenerateModelSpec[],
  limits?: Partial<GenerateLimits>,
): GenerateRunInput {
  const prompt = state.prompt.trim()
  if (!prompt) throw new Error('请先写下想要的画面（描述越具体越稳定）')
  if (prompt.length > 2000) throw new Error('描述太长了（上限 2000 字），请精简一下')

  const spec = items.find((item) => item.key === state.modelKey)
  if (!spec) throw new Error('请选择一个出图档位')
  if (!specMatchesKind(spec, state.kind)) {
    throw new Error(
      `档位「${spec.label}」是${String(spec.kind) === 'i2i' ? '参考图改款' : '文生图'}模型，` +
        `请切换生成方式或换一个档位`,
    )
  }

  const maxCount = Number(limits?.max_count ?? 4)
  const count = Math.floor(Number(state.count))
  if (!Number.isFinite(count) || count < 1 || count > maxCount) {
    throw new Error(`张数需要在 1~${maxCount} 之间`)
  }

  const size = SIZE_PRESETS.find((preset) => preset.key === state.sizeKey) ?? SIZE_PRESETS[0]
  const maxPixels = Number(limits?.max_pixels ?? 1024 * 1024)
  if (size.width * size.height > maxPixels) {
    throw new Error(`尺寸 ${size.width}×${size.height} 超出后端上限，请换一个比例`)
  }

  const refs = state.referenceIds.filter(Boolean)
  if (state.kind === 'i2i') {
    const maxRefs = Number(spec.max_refs ?? 10)
    if (refs.length < 1) throw new Error('参考图改款需要至少 1 张参考素材')
    if (refs.length > maxRefs) throw new Error(`这个档位最多 ${maxRefs} 张参考素材`)
  }
  if (state.kind === 't2i' && refs.length > 0) {
    throw new Error('文生图不接受参考素材，请把生成方式切换为「参考图改款」')
  }

  return {
    kind: state.kind,
    prompt,
    negative: state.negative.trim() || undefined,
    width: size.width,
    height: size.height,
    steps: Number(spec.defaults?.steps ?? 8),
    cfg: spec.defaults?.cfg,
    seed: parseSeed(state.seedText),
    count,
    model_key: spec.key,
    reference_ids: refs.length > 0 ? refs : undefined,
  }
}
