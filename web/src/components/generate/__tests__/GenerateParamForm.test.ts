/**
 * 参数面板的档位时序：**探测未完成时也要把「从详情页指定档位」选上**。
 *
 * 真实缺陷（2026-10-24 用户报）：从素材详情点「图生图（未审查）」跳进来，
 * `/generate/status` 要探测 ComfyUI + 权重文件（实测 **4.4 秒**），这期间面板只有
 * 内置的「兜底两档」，里面没有未审查档位：
 * - 页面先闪出两档、几秒后第三档才冒出来（观感问题）；
 * - 更严重：请求的档位当次没找到就被丢弃 → 到页面时**没有选中未审查版**。
 *
 * 现在的约定：
 * 1. 请求的档位只「真正命中」时才认领，列表晚到也能补选；
 * 2. 探测未回来时用上次的目录缓存渲染档位（就绪状态仍等探测）；没有缓存则显示「正在读取」，
 *    不再渲染假档位。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

import GenerateParamForm from '../GenerateParamForm.vue'
import type { GenerateStatus } from '@/api/generate'

const poseMocks = vi.hoisted(() => ({
  fetchPoses: vi.fn(),
  fetchPosePrompt: vi.fn(),
}))

vi.mock('@/api/poseGallery', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/poseGallery')>()
  return {
    ...actual,
    fetchPoses: poseMocks.fetchPoses,
    fetchPosePrompt: poseMocks.fetchPosePrompt,
  }
})

const QUICK_POSE = {
  id: 'full_sexy_P001_front',
  name: 'S形站姿',
  system: '全身单人・性感系',
  category: '站姿',
  angle: '正面',
  pose_no: 'P001',
  thumb_url: 'https://example.com/thumbs/q.jpg',
  image_url: 'https://example.com/img/q.png',
}

beforeEach(() => {
  poseMocks.fetchPoses.mockReset()
  poseMocks.fetchPoses.mockResolvedValue({
    items: [QUICK_POSE],
    total: 1,
    page: 1,
    size: 100,
    note: '',
  })
  poseMocks.fetchPosePrompt.mockReset()
  poseMocks.fetchPosePrompt.mockResolvedValue({ pose_id: QUICK_POSE.id, prompt: null })
})

/** 后端 MODEL_SPECS 的三档目录（探测结果里就是这样下发的） */
const MODELS_META = {
  z_image_int8: { label: 'Z-Image-Turbo int8（快）', kind: 't2i', defaults: {} },
  qwen_2_1_i2i: { label: 'Qwen-Image 2.1（参考图改款）', kind: 'i2i', defaults: {} },
  qwen_2_1_uc_i2i: {
    label: 'Qwen-Image 2.1 未审查版（参考图改款）',
    kind: 'i2i',
    defaults: {},
    uncensored: true,
    notice: '该档位使用无内容审查的权重',
  },
} as GenerateStatus['models_meta']

const READY_STATUS: GenerateStatus = {
  ready: true,
  reason: null,
  comfyui: { version: '0.42.1', vram_total_gib: 15.9, vram_free_gib: 14.8 },
  models: { z_image_int8: 'ok', qwen_2_1_i2i: 'ok', qwen_2_1_uc_i2i: 'ok' },
  ollama_resident: [],
  models_meta: MODELS_META,
}

const CLOUD_STATUS: GenerateStatus = {
  ...READY_STATUS,
  models: { ...READY_STATUS.models, seedream_5_0_flash: 'ok' },
  models_meta: {
    ...MODELS_META,
    seedream_5_0_flash: {
      label: 'Doubao-Seedream-5.0-flash',
      short_label: 'Seedream 5.0 Flash',
      description: '快速图像创作，精准编辑，图层拆分与透明背景',
      model_id: 'doubao-seedream-5-0-flash-260915',
      kind: 'i2i',
      defaults: { width: 1536, height: 2048, steps: 1, cfg: 1 },
      provider: 'ark',
      cost_per_image_cny: 0.12,
      supports_seed: false,
      supports_negative: false,
      requires_upload: true,
      max_poses: 10,
      max_refs: 9,
    },
  },
  ark: {
    ready: true,
    reason: null,
    model: 'doubao-seedream-5-0-flash-260915',
    base_url: 'https://ark',
  },
}

/** 五款 Seedream 云端模型同时存在时的目录（仅 UI 渲染用，就绪状态统一为 ok） */
const FIVE_CLOUD_STATUS: GenerateStatus = {
  ...CLOUD_STATUS,
  models: {
    ...CLOUD_STATUS.models,
    seedream_5_5: 'ok',
    seedream_5_0_pro: 'ok',
    seedream_5_0_lite: 'ok',
    seedream_4_5: 'ok',
  },
  models_meta: {
    ...CLOUD_STATUS.models_meta,
    seedream_5_5: {
      label: 'Doubao-Seedream-5.5',
      short_label: 'Seedream 5.5',
      description: '编辑更稳，支持透明背景与可编辑图层',
      badge: '最新',
      model_id: 'doubao-seedream-5-5-261028',
      kind: 'i2i',
      defaults: {},
      provider: 'ark',
      cost_per_image_cny: 0.23,
      supports_seed: false,
      supports_negative: false,
      requires_upload: true,
      max_poses: 10,
      max_refs: 9,
    },
    seedream_5_0_pro: {
      label: 'Doubao-Seedream-5.0-pro',
      short_label: 'Seedream 5.0 Pro',
      description: '精准图像编辑，解锁图层自由',
      model_id: 'doubao-seedream-5-0-pro-260628',
      kind: 'i2i',
      defaults: {},
      provider: 'ark',
      cost_per_image_cny: 0.32,
      supports_seed: false,
      supports_negative: false,
      requires_upload: true,
      max_poses: 10,
      max_refs: 9,
    },
    seedream_5_0_lite: {
      label: 'Doubao-Seedream-5.0-lite',
      short_label: 'Seedream 5.0 Lite',
      description: '更智能可控创作，实时检索',
      model_id: 'doubao-seedream-5-0-260128',
      kind: 'i2i',
      defaults: {},
      provider: 'ark',
      cost_per_image_cny: 0.24,
      supports_seed: false,
      supports_negative: false,
      requires_upload: true,
      max_poses: 10,
      max_refs: 9,
    },
    seedream_4_5: {
      label: 'Doubao-Seedream-4.5',
      short_label: 'Seedream 4.5',
      description: '多图稳定融合，4K 超高清',
      model_id: 'doubao-seedream-4-5-251128',
      kind: 'i2i',
      defaults: {},
      provider: 'ark',
      cost_per_image_cny: 0.27,
      supports_seed: false,
      supports_negative: false,
      requires_upload: true,
      max_poses: 10,
      max_refs: 9,
    },
  },
}

function mountForm(props: Record<string, unknown> = {}) {
  return mount(GenerateParamForm, {
    props: {
      status: null,
      ready: false,
      submitting: false,
      active: false,
      initialRefIds: '',
      promptFrom: vi.fn(),
      ...props,
    },
    global: { plugins: [ArcoVue] },
  })
}

function checkedValue(wrapper: ReturnType<typeof mountForm>): string | undefined {
  const checked = wrapper
    .findAll('input[type="radio"]')
    .find((el) => (el.element as HTMLInputElement).checked)
  return checked?.attributes('value')
}

describe('GenerateParamForm 档位时序', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('探测未返回：不渲染假档位，只说明在等什么', async () => {
    const wrapper = mountForm()
    await flushPromises()

    expect(wrapper.findAll('input[type="radio"]')).toHaveLength(0)
    expect(wrapper.text()).toContain('正在读取模型档位')
  })

  it('回归：请求的未审查档位不会因「首次列表里没有」而被丢弃', async () => {
    const wrapper = mountForm({
      initialModelKey: 'qwen_2_1_uc_i2i',
      initialRefIds: 'insp-abc',
    })
    await flushPromises()
    // 探测还没回来：档位列表为空，此时不能认领、也不能清空请求
    expect(wrapper.findAll('input[type="radio"]')).toHaveLength(0)

    await wrapper.setProps({ status: READY_STATUS, ready: true })
    await flushPromises()

    expect(checkedValue(wrapper)).toBe('qwen_2_1_uc_i2i')
    // 风险提示随未审查档位出现
    expect(wrapper.text()).toContain('该档位使用无内容审查的权重')
    // 参考素材 ID 也已回填
    const refInput = wrapper.find('input[placeholder*="参考素材 ID"]')
    expect((refInput.element as HTMLInputElement).value).toBe('insp-abc')
  })

  it('有目录缓存时进页面立即可选（不用等 4 秒探测），就绪状态仍等探测', async () => {
    const wrapper = mountForm({
      initialModelKey: 'qwen_2_1_uc_i2i',
      modelsMetaFallback: MODELS_META,
    })
    await flushPromises()

    // 立刻就能看到三档，并且已选中未审查版
    expect(wrapper.findAll('input[type="radio"]')).toHaveLength(3)
    expect(checkedValue(wrapper)).toBe('qwen_2_1_uc_i2i')
    expect(wrapper.text()).toContain('就绪状态正在探测')

    // 探测回来后档位不变（就绪状态变成真实值，不会把用户的选择顶掉）
    await wrapper.setProps({ status: READY_STATUS, ready: true })
    await flushPromises()
    expect(checkedValue(wrapper)).toBe('qwen_2_1_uc_i2i')
    expect(wrapper.text()).not.toContain('就绪状态正在探测')
  })

  it('没指定档位时仍默认挑「就绪且非未审查」的（不打乱原规则）', async () => {
    const wrapper = mountForm({ modelsMetaFallback: MODELS_META })
    await flushPromises()
    expect(checkedValue(wrapper)).toBe('z_image_int8')
  })

  it('回归：只带 initialRefIds（「用这张图改款」）且档位表晚到时，表到齐后自动选图生图', async () => {
    // 首访无目录缓存：探测未返回时 allModels 为空，onMounted 的 selectModelByKind 是空操作
    const wrapper = mountForm({ initialRefIds: 'abc123' })
    await flushPromises()
    expect(wrapper.findAll('input[type="radio"]')).toHaveLength(0)

    // 探测回来（后端顺序里 t2i 排第一，若按「就绪且非未审查」会挑到文生图 → 参考图静默失效）
    await wrapper.setProps({ status: READY_STATUS, ready: true })
    await flushPromises()

    expect(checkedValue(wrapper)).toBe('qwen_2_1_i2i')
  })
})

describe('已选参考图缩略图（描述框上方）', () => {
  const REFS = [
    { id: 'ref-a', file_path: 'images/a.jpg', thumbnail_path: 'thumbnails/a.jpg' },
    { id: 'ref-b', file_path: 'images/b.jpg', thumbnail_path: null },
  ]

  it('图生图下渲染缩略图条：编号、顺序与提示', async () => {
    const wrapper = mountForm({
      status: READY_STATUS,
      ready: true,
      initialRefIds: 'ref-a, ref-b',
      referenceItems: REFS,
    })
    await flushPromises()

    const thumbs = wrapper.findAll('.gen-ref-thumb')
    expect(thumbs).toHaveLength(2)
    // 编号即参考顺序（第 1 张是主参考）
    expect(thumbs[0].find('.gen-ref-thumb-index').text()).toBe('1')
    expect(thumbs[1].find('.gen-ref-thumb-index').text()).toBe('2')
    // 缩略图优先用 thumbnail_path，缺了退回原图
    expect(thumbs[0].find('img').attributes('src')).toContain('thumbnails/a.jpg')
    expect(thumbs[1].find('img').attributes('src')).toContain('images/b.jpg')
    expect(wrapper.text()).toContain('已选参考（2）')
  })

  it('点某张缩略图抛出下标（视图据此打开大图并定位）', async () => {
    const wrapper = mountForm({
      status: READY_STATUS,
      ready: true,
      initialRefIds: 'ref-a, ref-b',
      referenceItems: REFS,
    })
    await flushPromises()

    await wrapper.findAll('.gen-ref-thumb')[1].trigger('click')
    expect(wrapper.emitted('browse-references')?.[0]).toEqual([1])
  })

  it('参考 id 变化时抛给视图（视图据此拉缩略图），挂载时也抛一次', async () => {
    const wrapper = mountForm({ status: READY_STATUS, ready: true, initialRefIds: 'ref-a' })
    await flushPromises()
    // 首次渲染（此时还没读到 initialRefIds）会先抛一次空数组，onMounted 预填后补发真实的
    expect((wrapper.emitted('reference-ids-change') ?? []).at(-1)?.[0]).toEqual(['ref-a'])

    // 手输多个 id：同样抛出去（顺序保持不变）
    const input = wrapper.find('input[placeholder*="参考素材 ID"]')
    await input.setValue('ref-a, ref-b')
    const events = wrapper.emitted('reference-ids-change') ?? []
    expect(events.at(-1)?.[0]).toEqual(['ref-a', 'ref-b'])
  })

  it('没有已选参考时不渲染缩略图条（不占描述框的空间）', async () => {
    const wrapper = mountForm({ status: READY_STATUS, ready: true, referenceItems: [] })
    await flushPromises()
    expect(wrapper.find('.gen-ref-strip').exists()).toBe(false)
  })
})

// ── 换姿势（姿势参考）──

const POSE_FIXTURE = {
  id: 'full_std_P001_front',
  name: 'S形站姿',
  system: '全身单人・标准系',
  category: '站姿',
  angle: '正面',
  pose_no: 'P001',
  thumb_url: 'https://example.com/thumbs/a.jpg',
  image_url: 'https://example.com/img/a.png',
}

/** 姿势弹窗 stub：直接把「选中」事件回抛给参数面板，避免真弹窗在 jsdom 里的 teleport 麻烦。 */
const PosePickerStub = {
  name: 'PosePickerModal',
  props: ['visible', 'selectedId', 'selectedIds', 'multiple'],
  emits: ['update:visible', 'select', 'selectMultiple'],
  template: '<div class="pose-picker-stub" />',
}

describe('GenerateParamForm 换姿势', () => {
  function mountPoseForm(props: Record<string, unknown> = {}) {
    return mount(GenerateParamForm, {
      props: {
        status: READY_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        promptFrom: vi.fn(),
        ...props,
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
  }

  afterEach(() => {
    vi.restoreAllMocks()
  })

  /** 点姿势生成方式单选框（text=文生图 / lineart=线稿参考） */
  async function switchPoseMode(wrapper: ReturnType<typeof mountPoseForm>, mode: string) {
    const radio = wrapper
      .findAll('input[type="radio"]')
      .find((r) => (r.element as HTMLInputElement).value === mode)
    expect(radio, `找不到生成方式单选项 ${mode}`).toBeTruthy()
    await radio!.setValue(true)
    await flushPromises()
  }

  it('选姿势后默认按线稿参考（图生图）提交，并带 pose_id', async () => {
    const wrapper = mountPoseForm()
    await flushPromises()
    await wrapper.find('textarea').setValue('换成这个姿势')

    const picker = wrapper.findComponent({ name: 'PosePickerModal' })
    picker.vm.$emit('select', POSE_FIXTURE)
    await flushPromises()

    // 已选姿势会显示名称与角度，并提供「插入姿势描述」快捷
    expect(wrapper.text()).toContain('S形站姿')
    expect(wrapper.text()).toContain('插入姿势描述')

    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    expect(submitBtn).toBeTruthy()
    await submitBtn!.trigger('click')

    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.kind).toBe('i2i')
    expect(payload.pose_id).toBe(POSE_FIXTURE.id)
    expect(payload.reference_ids).toEqual(['ref-a'])
  })

  it('默认线稿参考时参考上限为 9 张（姿势图占 1 张额度）', async () => {
    const wrapper = mountPoseForm()
    await flushPromises()

    const picker = wrapper.findComponent({ name: 'PosePickerModal' })
    picker.vm.$emit('select', POSE_FIXTURE)
    await flushPromises()
    expect(wrapper.text()).toContain('/9')

    // 9 张主体参考 + 姿势 = 合法，可以提交
    const input = wrapper.find('input[placeholder*="参考素材 ID"]')
    const nine = Array.from({ length: 9 }, (_, i) => `ref-${i}`).join(', ')
    await input.setValue(nine)
    await wrapper.find('textarea').setValue('换姿势')
    let submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    expect(submitBtn!.attributes('disabled')).toBeUndefined()

    // 10 张主体参考 + 姿势 = 超上限，按钮禁用
    const ten = Array.from({ length: 10 }, (_, i) => `ref-${i}`).join(', ')
    await input.setValue(ten)
    submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    expect(submitBtn!.attributes('disabled')).toBeDefined()

    // 切文字描述（文生图）后不再需要参考图 → 参考输入区隐藏，不再显示 9 张上限
    await switchPoseMode(wrapper, 'text')
    expect(wrapper.text()).not.toContain('/9')
  })

  it('选姿势默认切未审查版（第三个档位）；切文字描述后换文生图档位', async () => {
    const wrapper = mountPoseForm()
    await flushPromises()
    // 未选姿势前：i2i 默认按「就绪且非未审查」→ 第二个（有审查）
    expect(checkedValue(wrapper as never)).toBe('qwen_2_1_i2i')

    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('select', POSE_FIXTURE)
    await flushPromises()
    // 默认线稿参考 → 第三个未审查档位
    expect(checkedValue(wrapper as never)).toBe('qwen_2_1_uc_i2i')
    expect(wrapper.text()).toContain('未审查')

    await switchPoseMode(wrapper, 'text')
    expect(checkedValue(wrapper as never)).toBe('z_image_int8')
  })

  it('从详情页「换个姿势」进入时默认未审查第三档', async () => {
    const wrapper = mountPoseForm({ initialPoseLib: true })
    await flushPromises()
    expect(checkedValue(wrapper as never)).toBe('qwen_2_1_uc_i2i')
  })

  it('从详情页「换个姿势」默认云端换姿势，且不预选任何姿态', async () => {
    const wrapper = mountPoseForm({
      status: CLOUD_STATUS,
      initialPoseLib: true,
      initialPoseCloud: true,
      initialModelKey: 'seedream_5_0_flash',
    })
    await flushPromises()

    expect(checkedValue(wrapper as never)).toBe('seedream_5_0_flash')
    expect(wrapper.text()).toContain('Seedream 5.0 Flash')
    const picker = wrapper.findComponent({ name: 'PosePickerModal' })
    expect(picker.props('visible')).toBe(true)
    expect(picker.props('selectedId')).toBeUndefined()
    expect(picker.props('selectedIds')).toEqual([])
  })

  it('选姿势时自动填入 pose_prompts 的提示词，并用于提交', async () => {
    poseMocks.fetchPosePrompt.mockResolvedValue({
      pose_id: POSE_FIXTURE.id,
      prompt: '数据库提示词：保持人物与服装，按参考姿势生成，全身照。',
    })
    const wrapper = mountPoseForm()
    await flushPromises()
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('select', POSE_FIXTURE)
    await flushPromises()

    const textarea = wrapper.find('textarea').element as HTMLTextAreaElement
    expect(textarea.value).toContain('数据库提示词')
    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    await submitBtn!.trigger('click')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(String(payload.prompt)).toContain('数据库提示词')
  })

  it('详情页带 model 参数进入后，再次「更换姿势」档位仍保持第三档', async () => {
    const wrapper = mountPoseForm({
      initialPoseLib: true,
      initialModelKey: 'qwen_2_1_uc_i2i',
    })
    await flushPromises()
    expect(checkedValue(wrapper as never)).toBe('qwen_2_1_uc_i2i')

    const picker = wrapper.findComponent({ name: 'PosePickerModal' })
    picker.vm.$emit('select', POSE_FIXTURE)
    await flushPromises()
    // 更换姿势不能把档位打回第一档（文生图）或第二档（普通改款）
    expect(checkedValue(wrapper as never)).toBe('qwen_2_1_uc_i2i')
  })

  it('清除姿势后提交不再带 pose_id', async () => {
    const wrapper = mountPoseForm()
    await flushPromises()
    await wrapper.find('textarea').setValue('换姿势')
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('select', POSE_FIXTURE)
    await flushPromises()

    const clearBtn = wrapper.findAll('button').find((b) => b.text() === '清除')
    expect(clearBtn).toBeTruthy()
    await clearBtn!.trigger('click')
    await flushPromises()

    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    await submitBtn!.trigger('click')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.pose_id).toBeUndefined()
  })

  it('插入姿势描述按体系换构图词（上半身不写全身照）', async () => {
    const upperPose = {
      ...POSE_FIXTURE,
      id: 'upper_P003_low',
      name: '半身坐姿',
      system: '上半身单人',
      angle: '俯视',
    }
    const wrapper = mountPoseForm()
    await flushPromises()
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('select', upperPose)
    await flushPromises()

    const insertBtn = wrapper.findAll('button').find((b) => b.text() === '插入姿势描述')
    await insertBtn!.trigger('click')
    await flushPromises()

    const textarea = wrapper.find('textarea').element as HTMLTextAreaElement
    expect(textarea.value).toContain('上半身构图（半身照）')
    expect(textarea.value).not.toContain('全身照')
  })

  it('带入历史参数时恢复姿势（不静默丢失）', async () => {
    const wrapper = mountPoseForm()
    await flushPromises()

    ;(
      wrapper.vm as unknown as {
        applyRunPayload: (payload: Record<string, unknown>) => void
      }
    ).applyRunPayload({
      prompt: '换姿势',
      model_key: 'qwen_2_1_i2i',
      reference_ids: ['ref-a'],
      params: { pose_id: POSE_FIXTURE.id },
      pose: POSE_FIXTURE,
    })
    await flushPromises()

    expect(wrapper.text()).toContain('S形站姿')
    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    await submitBtn!.trigger('click')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.pose_id).toBe(POSE_FIXTURE.id)
  })
})

describe('GenerateParamForm 一键出图', () => {
  function mountQuickForm() {
    return mount(GenerateParamForm, {
      props: {
        status: READY_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue] },
    })
  }

  it('面板发出 run：套用姿势/张数/步数、切未审查档位并自动补描述', async () => {
    const wrapper = mountQuickForm()
    await flushPromises()

    const panel = wrapper.findComponent({ name: 'QuickPoseBatchPanel' })
    expect(panel.exists(), '参数面板应有一键出图面板').toBe(true)
    panel.vm.$emit('run', { pose: QUICK_POSE, count: 3, steps: 12, round: 1, rounds: 1 })
    await flushPromises()

    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.kind).toBe('i2i')
    expect(payload.model_key).toBe('qwen_2_1_uc_i2i')
    expect(payload.pose_id).toBe(QUICK_POSE.id)
    expect(payload.count).toBe(3)
    expect(payload.steps).toBe(12)
    expect(payload.reference_ids).toEqual(['ref-a'])
    // 描述为空时自动补姿势模板（默认线稿参考），并带上姿势名/角度
    expect(String(payload.prompt)).toContain('保持第 1 张参考图')
    expect(String(payload.prompt)).toContain(QUICK_POSE.name)
    expect(String(payload.prompt)).toContain(QUICK_POSE.angle)
    // 面板的「下一个姿势」同步显示在姿势卡片里
    expect(wrapper.text()).toContain(QUICK_POSE.name)
    wrapper.unmount()
  })

  it('没有参考图时线稿参考模式禁一键出图（避免白提交）', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: READY_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: '',
        initialModelKey: 'qwen_2_1_i2i',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue] },
    })
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('一键出图'))
    expect(btn?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

describe('云端 Seedream 档位', () => {
  it('同时展示五款 Seedream 模型、能力描述与「最新」角标', async () => {
    const wrapper = mountForm({ status: FIVE_CLOUD_STATUS })
    await flushPromises()

    for (const name of [
      'Seedream 5.5',
      'Seedream 5.0 Flash',
      'Seedream 5.0 Pro',
      'Seedream 5.0 Lite',
      'Seedream 4.5',
    ]) {
      expect(wrapper.text()).toContain(name)
    }
    expect(wrapper.text()).toContain('最新')
    expect(wrapper.text()).toContain('支持透明背景与可编辑图层')
    wrapper.unmount()
  })

  it('选中云端档位后隐藏步数/seed，显示云端费用与隐私说明', async () => {
    const wrapper = mountForm({
      status: CLOUD_STATUS,
      ready: true,
      initialRefIds: 'ref-a',
      initialModelKey: 'seedream_5_0_flash',
    })
    await flushPromises()
    expect(wrapper.text()).toContain('云端')
    expect(wrapper.text()).toContain('本次云端预计费用')
    expect(wrapper.text()).toContain('加水印')
    // 云端档位不显示「性感系 399 姿势轮播」的一键出图，避免误触后队列空转
    expect(wrapper.text()).not.toContain('一键出图')
    // 本地档位的负向描述输入框在云端档位下隐藏（步数文字仍可能来自一键出图面板，不能按全文断言）
    expect(wrapper.find('input[placeholder*="例：模糊"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('云端价格缺失时显示「以实际账单为准」，不伪造 ¥0.12 默认价', async () => {
    const noCostStatus: GenerateStatus = {
      ...CLOUD_STATUS,
      models_meta: {
        ...CLOUD_STATUS.models_meta,
        seedream_5_0_flash: {
          ...CLOUD_STATUS.models_meta!.seedream_5_0_flash,
          cost_per_image_cny: undefined,
        },
      },
    }
    const wrapper = mountForm({
      status: noCostStatus,
      ready: true,
      initialRefIds: 'ref-a',
      initialModelKey: 'seedream_5_0_flash',
    })
    await flushPromises()
    expect(wrapper.text()).toContain('以实际账单为准')
    expect(wrapper.text()).not.toContain('¥0.12')
    wrapper.unmount()
  })

  it('云端多张输入图与输出档位都参与最终价格，并明确说明收费口径', async () => {
    const pricedStatus: GenerateStatus = {
      ...CLOUD_STATUS,
      models: { ...CLOUD_STATUS.models, seedream_5_5: 'ok' },
      models_meta: {
        ...CLOUD_STATUS.models_meta,
        seedream_5_5: {
          label: 'Doubao-Seedream-5.5',
          short_label: 'Seedream 5.5',
          kind: 'i2i',
          defaults: {},
          provider: 'ark',
          cost_per_image_cny: 0.23,
          cost_per_input_image_cny: 0.05,
          free_input_images: 0,
          output_price_tiers: [
            { max_pixels: 2_610_000, price_cny: 0.13 },
            { max_pixels: 4_630_000, price_cny: 0.23 },
          ],
          supports_seed: false,
          supports_negative: false,
          requires_upload: true,
          max_poses: 10,
          max_refs: 9,
        },
      },
    }
    const wrapper = mountForm({
      status: pricedStatus,
      ready: true,
      initialRefIds: 'ref-a,ref-b',
      initialModelKey: 'seedream_5_5',
    })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('多张输入图也会收费')
    expect(text).toContain('输入图 3 张')
    expect(text).toContain('输入图 3 张（¥0.05/张）')
    expect(text).toContain('单次合计 ¥0.38')
    expect(text).toContain('输出 ¥0.13/张起')
    expect(text).toContain('输入 ¥0.05/张')
    wrapper.unmount()
  })

  it('多选姿态后一次提交多个云端批次（每姿态一个 payload）', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    const second = { ...POSE_FIXTURE, id: 'full_std_P002_front', name: '第二个姿势' }
    wrapper
      .findComponent({ name: 'PosePickerModal' })
      .vm.$emit('selectMultiple', [POSE_FIXTURE, second])
    await flushPromises()
    expect(wrapper.text()).toContain('已选 2 / 10 个姿态')

    sessionStorage.setItem('fashion-inspo:ark-upload-confirmed', '1')
    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成 2 张'))
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()

    const payloads = wrapper.emitted('submitBatch')?.[0]?.[0] as Array<Record<string, unknown>>
    expect(payloads).toHaveLength(2)
    expect(payloads.map((p) => p.pose_id)).toEqual([POSE_FIXTURE.id, second.id])
    expect(payloads[0].model_key).toBe('seedream_5_0_flash')
    wrapper.unmount()
  })

  it('云端支持多张参考图（1~9 张），不再要求恰好 1 张', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a, ref-b, ref-c',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('selectMultiple', [POSE_FIXTURE])
    await flushPromises()
    sessionStorage.setItem('fashion-inspo:ark-upload-confirmed', '1')

    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成 1 张'))
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()

    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.reference_ids).toEqual(['ref-a', 'ref-b', 'ref-c'])
    expect(payload.prompt).toBe('')
    wrapper.unmount()
  })

  it('云端参考图超过 9 张时禁止提交', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: Array.from({ length: 10 }, (_, i) => `ref-${i}`).join(','),
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('selectMultiple', [POSE_FIXTURE])
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成 1 张'))
    expect(btn?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('首次云端提交先弹隐私确认，未确认不发出批次', async () => {
    sessionStorage.clear()
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('selectMultiple', [POSE_FIXTURE])
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成 1 张'))
    await btn!.trigger('click')
    await flushPromises()

    expect(document.body.textContent).toContain('云端出图需要上传图片')
    expect(wrapper.emitted('submitBatch')).toBeUndefined()
    wrapper.unmount()
  })

  it('带入云端历史参数：size / 水印 / 姿态一并恢复（P1-4）', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()

    ;(
      wrapper.vm as unknown as {
        applyRunPayload: (payload: Record<string, unknown>) => void
      }
    ).applyRunPayload({
      model_key: 'seedream_5_0_flash',
      prompt: '换成红色背景',
      reference_ids: ['ref-a'],
      params: { size: '1024x1024', watermark: true },
      pose: POSE_FIXTURE,
    })
    await flushPromises()

    expect(wrapper.text()).toContain(POSE_FIXTURE.name)
    sessionStorage.setItem('fashion-inspo:ark-upload-confirmed', '1')
    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成 1 张'))
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()

    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.size).toBe('1024x1024')
    expect(payload.watermark).toBe(true)
    expect(payload.pose_id).toBe(POSE_FIXTURE.id)
    wrapper.unmount()
  })

  it('双人姿态被过滤掉（P1-5：单人物模板无法承载双人）', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    const dual = { ...POSE_FIXTURE, id: 'dual_pose', name: '双人合照', system: '双人合照（情侣）' }
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('selectMultiple', [dual])
    await flushPromises()

    expect(wrapper.text()).toContain('已选 0 / 10 个姿态')
    const btn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    expect(btn?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('云端姿态上限取后端 max_poses（SEEDREAM_MAX_POSES 可配置）', async () => {
    const limited: GenerateStatus = {
      ...CLOUD_STATUS,
      models_meta: {
        ...CLOUD_STATUS.models_meta,
        seedream_5_0_flash: {
          ...CLOUD_STATUS.models_meta!.seedream_5_0_flash!,
          max_poses: 2,
        },
      },
    }
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: limited,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        initialModelKey: 'seedream_5_0_flash',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    const poses = [1, 2, 3].map((n) => ({
      ...POSE_FIXTURE,
      id: `pose-${n}`,
      name: `姿势${n}`,
    }))
    wrapper.findComponent({ name: 'PosePickerModal' }).vm.$emit('selectMultiple', poses)
    await flushPromises()

    expect(wrapper.text()).toContain('已选 2 / 2 个姿态')
    wrapper.unmount()
  })
})

describe('GenerateParamForm 姿势提示词不累积', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('换姿势后旧姿势提示词被替换，用户补充内容保留', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: READY_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()
    const picker = wrapper.findComponent({ name: 'PosePickerModal' })
    await picker.vm.$emit('select', POSE_FIXTURE)
    await flushPromises()

    const insert = () =>
      wrapper
        .findAll('button')
        .find((b) => b.text() === '插入姿势描述')!
        .trigger('click')
    await insert()
    await flushPromises()
    await wrapper
      .find('textarea')
      .setValue(
        `${(wrapper.find('textarea').element as HTMLTextAreaElement).value}\n用户补充：镜头低一点`,
      )

    const nextPose = { ...POSE_FIXTURE, id: 'full_std_P002_side', name: '侧身站姿', angle: '侧面' }
    await picker.vm.$emit('select', nextPose)
    await flushPromises()
    await insert()
    await flushPromises()

    const value = (wrapper.find('textarea').element as HTMLTextAreaElement).value
    expect(value).toContain('侧身站姿')
    expect(value).toContain('用户补充：镜头低一点')
    expect(value).not.toContain('S形站姿')
    wrapper.unmount()
  })

  it('文生图也显式提交当前选中的 model_key', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: READY_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: '',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue] },
    })
    await flushPromises()
    await wrapper.find('textarea').setValue('一件白衬衫')
    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成'))
    await submitBtn!.trigger('click')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as Record<string, unknown>
    expect(payload.model_key).toBe('z_image_int8')
    wrapper.unmount()
  })
})

describe('GenerateParamForm 历史带入姿势的档位保持', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('带入云端历史参数时 poseMode watcher 不把档位换回本地', async () => {
    const wrapper = mount(GenerateParamForm, {
      props: {
        status: CLOUD_STATUS,
        ready: true,
        submitting: false,
        active: false,
        initialRefIds: 'ref-a',
        promptFrom: vi.fn(),
      },
      global: { plugins: [ArcoVue], stubs: { PosePickerModal: PosePickerStub } },
    })
    await flushPromises()

    ;(
      wrapper.vm as unknown as {
        applyRunPayload: (payload: Record<string, unknown>) => void
      }
    ).applyRunPayload({
      prompt: '云端姿势',
      model_key: 'seedream_5_0_flash',
      reference_ids: ['ref-a'],
      params: { pose_id: POSE_FIXTURE.id },
      pose: POSE_FIXTURE,
    })
    await flushPromises()

    expect(checkedValue(wrapper)).toBe('seedream_5_0_flash')
    wrapper.unmount()
  })

  it('带入云端历史时优先回填原始 user_prompt，避免把已包装描述再包装一次', async () => {
    const wrapper = mountForm({
      status: CLOUD_STATUS,
      ready: true,
      initialRefIds: 'ref-a',
      initialModelKey: 'seedream_5_0_flash',
    })
    await flushPromises()
    ;(
      wrapper.vm as unknown as {
        applyRunPayload: (payload: Record<string, unknown>) => void
      }
    ).applyRunPayload({
      prompt: '图1中的人物，按图2姿势重新拍摄。用户补充要求：换成红色背景',
      model_key: 'seedream_5_0_flash',
      reference_ids: ['ref-a'],
      params: { pose_id: POSE_FIXTURE.id, user_prompt: '换成红色背景' },
    })
    await flushPromises()
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe('换成红色背景')
    wrapper.unmount()
  })
})

describe('Qwen4 识别参考图', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('有参考图时可点击：调用 Qwen4 并把返回描述填入描述框', async () => {
    const promptFromQwen4 = vi.fn().mockResolvedValue('黑色短夹克配豹纹连裤袜，室内柔光。')
    const wrapper = mountForm({
      status: READY_STATUS,
      ready: true,
      initialRefIds: 'ref-a',
      promptFromQwen4,
    })
    await flushPromises()

    const button = wrapper
      .findAll('button')
      .find((item) => item.text().includes('Qwen4 识别参考图'))
    expect(button).toBeTruthy()
    await button!.trigger('click')
    await flushPromises()

    expect(promptFromQwen4).toHaveBeenCalledWith(['ref-a'])
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe(
      '黑色短夹克配豹纹连裤袜，室内柔光。',
    )
  })

  it('参考图超过 4 张时只传前 4 张（与后端上下文上限一致）', async () => {
    const promptFromQwen4 = vi.fn().mockResolvedValue('描述')
    const wrapper = mountForm({
      status: READY_STATUS,
      ready: true,
      initialRefIds: 'a,b,c,d,e',
      promptFromQwen4,
    })
    await flushPromises()

    const button = wrapper
      .findAll('button')
      .find((item) => item.text().includes('Qwen4 识别参考图'))
    await button!.trigger('click')
    await flushPromises()

    expect(promptFromQwen4).toHaveBeenCalledWith(['a', 'b', 'c', 'd'])
  })

  it('未选择参考图时按钮禁用', async () => {
    const wrapper = mountForm({ status: READY_STATUS, ready: true })
    await flushPromises()

    const button = wrapper
      .findAll('button')
      .find((item) => item.text().includes('Qwen4 识别参考图'))
    expect(button!.attributes('disabled')).toBeDefined()
  })
})
