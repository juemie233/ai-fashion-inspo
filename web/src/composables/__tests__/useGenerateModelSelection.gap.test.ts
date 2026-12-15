/**
 * 出图档位选择（`useGenerateModelSelection`）补缺用例。
 *
 * 该 composable 此前只被 GenerateParamForm 的组件测试间接覆盖，本文件直接锁住
 * 12-11 后新增的「云端五模型」元数据映射与卡片文案，以及三态档位表/待认领意图：
 *
 * - models_meta 里 short_label/description/badge/model_id/max_refs/max_poses 的
 *   缺省与类型归一（云端五档的卡片标题、能力描述、姿态/参考上限都靠它）；
 * - 目录三态：探测中（无 status）→ 缓存（modelsMetaFallback）→ 旧后端兜底两档；
 * - 外部指定档位 / 待定 kind 在档位表晚到时补选，命中后只提示一次；
 * - 本地/云端分组、任务标题/描述文案、就绪判断与 kind 默认值。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'

const mocks = vi.hoisted(() => ({
  message: { info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}))

vi.mock('@arco-design/web-vue', () => ({ Message: mocks.message }))

import { useGenerateModelSelection } from '../useGenerateModelSelection'
import type { GenerateStatus } from '@/api/generate'

type Meta = NonNullable<GenerateStatus['models_meta']>[string]

/** 构造一条档位元数据（默认 i2i/无特殊能力） */
function meta(overrides: Record<string, unknown> = {}): Meta {
  return {
    label: '默认档位',
    kind: 'i2i',
    defaults: {},
    ...overrides,
  } as unknown as Meta
}

function statusOf(
  entries: Record<string, Meta>,
  models: Record<string, string> = {},
): GenerateStatus {
  return {
    ready: true,
    reason: null,
    comfyui: {},
    models,
    ollama_resident: [],
    models_meta: entries,
  }
}

/** 本地三档（t2i / 普通 i2i / 未审查 i2i） */
const LOCAL_META: Record<string, Meta> = {
  z_image_int8: meta({ label: 'Z-Image-Turbo（文生图）', kind: 't2i' }),
  qwen_2_1_i2i: meta({ label: 'Qwen-Image 2.1（参考图改款）', kind: 'i2i' }),
  qwen_2_1_uc_i2i: meta({
    label: 'Qwen-Image 2.1 未审查版（参考图改款）',
    kind: 'i2i',
    uncensored: true,
    notice: '无内容审查',
  }),
}
const LOCAL_MODELS = { z_image_int8: 'ok', qwen_2_1_i2i: 'ok', qwen_2_1_uc_i2i: 'ok' }

const LOCAL_STATUS = statusOf(LOCAL_META, LOCAL_MODELS)

function setup(
  initial: {
    status?: GenerateStatus | null
    modelsMetaFallback?: GenerateStatus['models_meta'] | null
    initialModelKey?: string
  } = {},
) {
  const props = reactive({
    status: initial.status ?? null,
    modelsMetaFallback: initial.modelsMetaFallback ?? null,
    initialModelKey: initial.initialModelKey ?? '',
  })
  const api = useGenerateModelSelection(props)
  return { api, props }
}

describe('useGenerateModelSelection 补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  describe('档位目录三态与映射', () => {
    it('无 status 无缓存：档位为空、probing=true，无当前模型', () => {
      const { api } = setup()
      expect(api.allModels.value).toEqual([])
      expect(api.probing.value).toBe(true)
      expect(api.modelKey.value).toBe('')
      expect(api.currentModel.value).toBeNull()
      expect(api.modelReady.value).toBe(false)
      expect(api.kind.value).toBe('t2i')
    })

    it('探测中但有缓存目录：先按缓存列出档位（全部未就绪）、probing 仍为 true', () => {
      const { api } = setup({ modelsMetaFallback: LOCAL_META })
      expect(api.probing.value).toBe(true)
      expect(api.allModels.value.map((m) => m.key)).toEqual([
        'z_image_int8',
        'qwen_2_1_i2i',
        'qwen_2_1_uc_i2i',
      ])
      expect(api.allModels.value.every((m) => m.ready === false)).toBe(true)
      // 没有已就绪项时从全量里挑「非未审查」的第一个
      expect(api.modelKey.value).toBe('z_image_int8')
      expect(api.i2iReady.value).toBe(false)
    })

    it('旧后端（status 无 models_meta）：兜底两档，ready 由 models 探测结果决定', () => {
      const legacy = statusOf({}, { z_image_int8: 'ok' })
      delete legacy.models_meta
      const { api } = setup({ status: legacy })
      expect(api.probing.value).toBe(false)
      expect(api.allModels.value.map((m) => m.key)).toEqual(['z_image_int8', 'qwen_2_1_i2i'])
      expect(api.allModels.value.map((m) => m.ready)).toEqual([true, false])
      // 有就绪项时优先就绪的；i2i 档未就绪 → i2iReady=false
      expect(api.modelKey.value).toBe('z_image_int8')
      expect(api.i2iReady.value).toBe(false)
    })

    it('models_meta 字段缺省/异常值归一：cost/seed/negative/upload/max_poses/max_refs', () => {
      const { api } = setup({
        status: statusOf(
          {
            cloud_default: meta({
              label: '云端默认',
              provider: 'ark',
              short_label: null,
              description: null,
              badge: null,
              model_id: null,
              notice: null,
              cost_per_image_cny: null,
              supports_seed: false,
              supports_negative: false,
              requires_upload: true,
              max_poses: null,
              max_refs: 9,
            }),
            local_minimal: meta({ label: '本地极简', kind: 'weird-kind' }),
            cloud_zero_cost: meta({
              label: '零价',
              provider: 'ark',
              cost_per_image_cny: 0,
              max_poses: 2,
              max_refs: 0,
            }),
          },
          { cloud_default: 'ok' },
        ),
      })
      const [cloud, local, zero] = api.allModels.value
      expect(cloud).toMatchObject({
        key: 'cloud_default',
        shortLabel: '云端默认', // short_label 缺失回退 label
        description: '',
        badge: '',
        modelId: '',
        provider: 'ark',
        kind: 'i2i',
        ready: true,
        costPerImage: 0,
        supportsSeed: false,
        supportsNegative: false,
        requiresUpload: true,
        maxPoses: 10,
        maxRefs: 9,
      })
      expect(local).toMatchObject({
        key: 'local_minimal',
        kind: 't2i', // 非 i2i 一律归一为 t2i
        provider: 'comfyui', // 缺省 provider
        uncensored: false,
        notice: '',
        ready: false,
        costPerImage: 0,
        supportsSeed: true,
        supportsNegative: true,
        requiresUpload: false,
        maxPoses: 10,
        maxRefs: 10,
      })
      expect(zero).toMatchObject({ costPerImage: 0, maxPoses: 2, maxRefs: 0 })
    })

    it('云端五档：short_label/description/badge/model_id 映射到卡片字段', () => {
      const { api } = setup({
        status: statusOf(
          {
            seedream_5_5: meta({
              label: 'Doubao-Seedream-5.5',
              short_label: 'Seedream 5.5',
              description: '编辑更稳',
              badge: '最新',
              model_id: 'doubao-seedream-5-5-261028',
              provider: 'ark',
            }),
          },
          { seedream_5_5: 'ok' },
        ),
      })
      const option = api.allModels.value[0]
      expect(option).toMatchObject({
        shortLabel: 'Seedream 5.5',
        description: '编辑更稳',
        badge: '最新',
        modelId: 'doubao-seedream-5-5-261028',
      })
      expect(api.modelKey.value).toBe('seedream_5_5')
      expect(api.currentModel.value?.shortLabel).toBe('Seedream 5.5')
    })
  })

  describe('默认挑选与外部指定档位', () => {
    it('优先挑「就绪且非未审查」；就绪项全是未审查时退而求其次', () => {
      const allUncensored = statusOf(
        {
          uc: meta({ label: '未审查', uncensored: true }),
          t2i: meta({ label: '文生图', kind: 't2i' }),
        },
        { uc: 'ok', t2i: 'missing' },
      )
      const a = setup({ status: allUncensored })
      expect(a.api.modelKey.value).toBe('uc')

      const normal = setup({ status: LOCAL_STATUS })
      expect(normal.api.modelKey.value).toBe('z_image_int8')
    })

    it('初始指定档位：命中时选中并提示切档；前后空白会被裁掉', () => {
      const { api } = setup({
        status: LOCAL_STATUS,
        initialModelKey: '  qwen_2_1_uc_i2i  ',
      })
      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
      expect(mocks.message.info).toHaveBeenCalledWith(
        '已切到「Qwen-Image 2.1 未审查版（参考图改款）」，参考素材 ID 已填好',
      )
      expect(api.pendingModelKey.value).toBe('')
    })

    it('初始指定档位晚到：先按默认选，目录补上后补选并只提示一次', async () => {
      const { api, props } = setup({ initialModelKey: 'future_model' })
      expect(api.modelKey.value).toBe('')

      props.status = LOCAL_STATUS
      await nextTick()
      // 请求的档位还不在目录里：不能丢弃请求，先按默认规则选
      expect(api.modelKey.value).toBe('z_image_int8')
      expect(api.pendingModelKey.value).toBe('future_model')
      expect(mocks.message.info).not.toHaveBeenCalled()

      props.status = statusOf(
        { ...LOCAL_META, future_model: meta({ label: '未来模型' }) },
        { ...LOCAL_MODELS, future_model: 'ok' },
      )
      await nextTick()
      expect(api.modelKey.value).toBe('future_model')
      expect(api.pendingModelKey.value).toBe('')
      expect(mocks.message.info).toHaveBeenCalledTimes(1)
      expect(mocks.message.info).toHaveBeenCalledWith('已切到「未来模型」，参考素材 ID 已填好')
    })

    it('目录更新且仍包含当前档位时：不重置用户已选档位', async () => {
      const { api, props } = setup({ status: LOCAL_STATUS })
      api.modelKey.value = 'qwen_2_1_uc_i2i'

      props.status = statusOf(
        { ...LOCAL_META, seedream_5_5: meta({ label: '云端新档', provider: 'ark' }) },
        { ...LOCAL_MODELS, seedream_5_5: 'ok' },
      )
      await nextTick()

      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
    })

    it('当前档位从目录消失：按默认规则重新挑', async () => {
      const { api, props } = setup({ status: LOCAL_STATUS })
      api.modelKey.value = 'qwen_2_1_uc_i2i'

      props.status = statusOf({ z_image_int8: LOCAL_META.z_image_int8 }, { z_image_int8: 'ok' })
      await nextTick()

      expect(api.modelKey.value).toBe('z_image_int8')
    })

    it('待定 kind（pendingKind）：列表晚到时按 kind 选「就绪且非未审查」', async () => {
      const { api, props } = setup()
      // 模拟先点了换姿势、但档位表未到：记下 pendingKind=i2i
      api.pendingKind.value = 'i2i'
      api.pendingModelKey.value = ''

      props.status = LOCAL_STATUS
      await nextTick()

      // i2i 池里就绪且非未审查 → qwen_2_1_i2i（不是未审查版）
      expect(api.modelKey.value).toBe('qwen_2_1_i2i')
      expect(api.pendingKind.value).toBeNull()
    })

    it('待定 kind 池里只有未审查就绪项：退而选未审查', async () => {
      const { api, props } = setup()
      api.pendingKind.value = 'i2i'
      api.pendingModelKey.value = ''

      props.status = statusOf(
        {
          z_image_int8: LOCAL_META.z_image_int8,
          qwen_2_1_uc_i2i: LOCAL_META.qwen_2_1_uc_i2i,
        },
        { z_image_int8: 'ok', qwen_2_1_uc_i2i: 'ok' },
      )
      await nextTick()

      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
      expect(api.pendingKind.value).toBeNull()
    })
  })

  describe('手动切换动作', () => {
    it('selectModelByKind：按 kind 选就绪且非未审查项', () => {
      const { api } = setup({ status: LOCAL_STATUS })
      api.selectModelByKind('i2i')
      expect(api.modelKey.value).toBe('qwen_2_1_i2i')
      api.selectModelByKind('t2i')
      expect(api.modelKey.value).toBe('z_image_int8')
    })

    it('selectModelByKind：目标 kind 无候选时保持原选择（不写空 key）', () => {
      const { api } = setup({
        status: statusOf({ z_image_int8: LOCAL_META.z_image_int8 }, { z_image_int8: 'ok' }),
      })
      api.modelKey.value = 'z_image_int8'

      api.selectModelByKind('i2i')

      expect(api.modelKey.value).toBe('z_image_int8')
    })

    it('selectPoseModel：优先就绪的未审查图生图档位，并清空待认领请求', () => {
      const { api } = setup({ status: LOCAL_STATUS })
      api.pendingModelKey.value = 'old_request'

      api.selectPoseModel()

      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
      expect(api.pendingModelKey.value).toBe('')
      expect(api.pendingKind.value).toBeNull()
    })

    it('selectPoseModel：未审查档位未就绪但仍优先选它（换姿势默认走未审查）', () => {
      const { api } = setup({
        status: statusOf(LOCAL_META, {
          z_image_int8: 'ok',
          qwen_2_1_i2i: 'ok',
          qwen_2_1_uc_i2i: 'missing',
        }),
      })

      api.selectPoseModel()

      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
    })

    it('selectPoseModel：没有未审查档位时挑就绪项', () => {
      const { api } = setup({
        status: statusOf(
          {
            z_image_int8: LOCAL_META.z_image_int8,
            qwen_2_1_i2i: LOCAL_META.qwen_2_1_i2i,
          },
          { z_image_int8: 'ok', qwen_2_1_i2i: 'ok' },
        ),
      })

      api.selectPoseModel()

      expect(api.modelKey.value).toBe('qwen_2_1_i2i')
    })

    it('selectPoseModel：目录为空时记下 pendingModelKey 与 pendingKind=i2i', () => {
      const { api } = setup()
      api.selectPoseModel()

      expect(api.pendingModelKey.value).toBe('qwen_2_1_uc_i2i')
      expect(api.pendingKind.value).toBe('i2i')
      expect(api.modelKey.value).toBe('')
    })

    it('selectPoseTextModel：切文生图档位；目录为空时记下 pending 意图', () => {
      const { api } = setup({ status: LOCAL_STATUS })
      api.selectPoseModel()
      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')

      api.selectPoseTextModel()
      expect(api.modelKey.value).toBe('z_image_int8')
      expect(api.pendingModelKey.value).toBe('')
      expect(api.pendingKind.value).toBeNull()

      const empty = setup()
      empty.api.selectPoseTextModel()
      expect(empty.api.pendingModelKey.value).toBe('z_image_int8')
      expect(empty.api.pendingKind.value).toBe('t2i')
    })

    it('applyPoseMode：text 切文生图、lineart 切未审查图生图，并写 poseMode', () => {
      const { api } = setup({ status: LOCAL_STATUS })
      api.applyPoseMode('text')
      expect(api.poseMode.value).toBe('text')
      expect(api.modelKey.value).toBe('z_image_int8')

      api.applyPoseMode('lineart')
      expect(api.poseMode.value).toBe('lineart')
      expect(api.modelKey.value).toBe('qwen_2_1_uc_i2i')
    })
  })

  describe('分组、卡片文案与派生状态', () => {
    it('modelGroups：本地/云端分别成组，只有一侧时只出现该组', () => {
      const localOnly = setup({ status: LOCAL_STATUS })
      expect(localOnly.api.modelGroups.value).toEqual([
        { key: 'local', label: '本地 ComfyUI', models: localOnly.api.allModels.value },
      ])

      const cloudStatus = statusOf(
        {
          seedream_5_5: meta({ label: 'Doubao-Seedream-5.5', provider: 'ark' }),
          seedream_4_5: meta({ label: 'Doubao-Seedream-4.5', provider: 'ark' }),
        },
        { seedream_5_5: 'ok', seedream_4_5: 'ok' },
      )
      const cloudOnly = setup({ status: cloudStatus })
      expect(cloudOnly.api.modelGroups.value).toEqual([
        {
          key: 'cloud',
          label: '云端（素材会上传）',
          models: cloudOnly.api.allModels.value,
        },
      ])

      const mixed = setup({
        status: statusOf(
          {
            z_image_int8: LOCAL_META.z_image_int8,
            seedream_5_5: meta({ label: '云端', provider: 'ark' }),
          },
          { z_image_int8: 'ok', seedream_5_5: 'ok' },
        ),
      })
      expect(mixed.api.modelGroups.value.map((g) => g.label)).toEqual([
        '本地 ComfyUI',
        '云端（素材会上传）',
      ])
    })

    it('modelTaskTitle/Desc：云端优先用 shortLabel/description，缺失回退通用文案', () => {
      const { api } = setup({
        status: statusOf(
          {
            ark_full: meta({
              label: 'Doubao-Seedream-5.5',
              short_label: 'Seedream 5.5',
              description: '支持透明背景与可编辑图层',
              provider: 'ark',
            }),
            ark_bare: meta({ label: '', provider: 'ark' }),
            ark_only_label: meta({ label: 'Doubao-Seedream-4.5', provider: 'ark' }),
          },
          { ark_full: 'ok', ark_bare: 'ok', ark_only_label: 'ok' },
        ),
      })
      const [full, bare, onlyLabel] = api.allModels.value

      expect(api.modelTaskTitle(full)).toBe('Seedream 5.5')
      expect(api.modelTaskDesc(full)).toBe('支持透明背景与可编辑图层')
      // short_label/description 都为空：回退通用文案
      expect(api.modelTaskTitle(bare)).toBe('云端图生图')
      expect(api.modelTaskDesc(bare)).toBe('素材图 + 姿态图，上传云端')
      // 只有 label：标题回退到 label
      expect(api.modelTaskTitle(onlyLabel)).toBe('Doubao-Seedream-4.5')
    })

    it('modelTaskTitle/Desc：本地按未审查/文生图/参考图改款区分', () => {
      const { api } = setup({ status: LOCAL_STATUS })
      const byKey = new Map(api.allModels.value.map((m) => [m.key, m]))
      const t2i = byKey.get('z_image_int8')!
      const i2i = byKey.get('qwen_2_1_i2i')!
      const uc = byKey.get('qwen_2_1_uc_i2i')!

      expect(api.modelTaskTitle(t2i)).toBe('文生图')
      expect(api.modelTaskDesc(t2i)).toBe('只写描述，从零生成')
      expect(api.modelTaskTitle(i2i)).toBe('参考图改款')
      expect(api.modelTaskDesc(i2i)).toBe('用现有素材改服装/场景')
      expect(api.modelTaskTitle(uc)).toBe('未审查改款')
      expect(api.modelTaskDesc(uc)).toBe('无内容过滤的参考图改款')
    })

    it('派生状态：云端/本地档位的 isArk、requiresUpload、seed/negative 开关', () => {
      const cloudStatus = statusOf(
        {
          seedream_5_5: meta({
            label: '云端',
            provider: 'ark',
            supports_seed: false,
            supports_negative: false,
            requires_upload: true,
          }),
        },
        { seedream_5_5: 'ok' },
      )
      const { api } = setup({ status: cloudStatus })
      expect(api.isArk.value).toBe(true)
      expect(api.requiresUpload.value).toBe(true)
      expect(api.supportsSeed.value).toBe(false)
      expect(api.supportsNegative.value).toBe(false)
      expect(api.kind.value).toBe('i2i')
      expect(api.modelReady.value).toBe(true)

      const local = setup({ status: LOCAL_STATUS })
      expect(local.api.isArk.value).toBe(false)
      expect(local.api.requiresUpload.value).toBe(false)
      expect(local.api.supportsSeed.value).toBe(true)
      expect(local.api.supportsNegative.value).toBe(true)
      expect(local.api.modelReady.value).toBe(true)
      expect(local.api.i2iReady.value).toBe(true)
    })
  })
})
