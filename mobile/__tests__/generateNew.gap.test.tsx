/** 新建出图页（补缺）：模型目录失败重试、种子/负向描述、张数上限、空档位与防重复提交。
 *
 * 既有 `generateNew.test.tsx` 覆盖了档位渲染、空描述禁用、正常提交、云端计费与后端拒绝；
 * 这里补 12-11 新增的「重新加载」重试入口与表单校验的边界分支。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

const mockReplace = jest.fn()

jest.mock('expo-router', () => ({
  useRouter: () => ({ replace: mockReplace, push: jest.fn(), back: jest.fn() }),
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchGenerateModelSpecs: jest.fn(),
    submitGenerateRun: jest.fn(),
  }
})

import NewGenerateScreen from '../app/generate/new'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchGenerateModelSpecs: jest.Mock
  submitGenerateRun: jest.Mock
}

const MODELS = [
  { key: 'z_image_int8', label: 'Z-Image-Turbo int8', kind: 't2i', defaults: { steps: 8 } },
  {
    key: 'seedream_5_0_flash',
    label: '豆包 Seedream 5.0 Flash',
    kind: 't2i',
    cost_per_image_cny: 0.12,
  },
  { key: 'qwen_2_1_i2i', label: 'Qwen 参考图改款', kind: 'i2i', max_refs: 3 },
]

const DEFAULT_LIMITS = { max_count: 4, max_pixels: 1024 * 1024, max_steps: 50 }

function specs(items: unknown[] = MODELS, limits = DEFAULT_LIMITS) {
  return { items, limits }
}

async function renderReady(): Promise<void> {
  render(<NewGenerateScreen />)
  await waitFor(() => expect(screen.getByTestId('gen-prompt')).toBeTruthy())
}

beforeEach(() => {
  jest.clearAllMocks()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchGenerateModelSpecs.mockResolvedValue(specs())
  api.submitGenerateRun.mockResolvedValue({ run_id: 205, task_id: 980 })
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('模型目录加载失败与重试', () => {
  it('读取档位失败：展示错误与「重新加载」；重试成功后错误消失并渲染档位', async () => {
    api.fetchGenerateModelSpecs
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(specs())

    render(<NewGenerateScreen />)

    await waitFor(() =>
      expect(screen.getByText('读取模型档位失败，请检查后端服务后重试')).toBeTruthy(),
    )
    expect(screen.queryByTestId('gen-model-z_image_int8')).toBeNull()

    fireEvent.press(screen.getByText('重新加载'))

    await waitFor(() => expect(screen.getByTestId('gen-model-z_image_int8')).toBeTruthy())
    expect(api.fetchGenerateModelSpecs).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('读取模型档位失败，请检查后端服务后重试')).toBeNull()
  })

  it('重试仍失败：错误保留，可再次重试', async () => {
    api.fetchGenerateModelSpecs.mockRejectedValue(new Error('still down'))

    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByText('重新加载')).toBeTruthy())

    fireEvent.press(screen.getByText('重新加载'))

    await waitFor(() => expect(api.fetchGenerateModelSpecs).toHaveBeenCalledTimes(2))
    expect(screen.getByText('读取模型档位失败，请检查后端服务后重试')).toBeTruthy()
    expect(screen.getByText('重新加载')).toBeTruthy()
  })

  it('断网时已填写的内容：重新加载成功后全部保留，并自动回填默认档位', async () => {
    api.fetchGenerateModelSpecs
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(specs())

    render(<NewGenerateScreen />)
    await waitFor(() =>
      expect(screen.getByText('读取模型档位失败，请检查后端服务后重试')).toBeTruthy(),
    )

    // 断网期间用户已填描述、负向词、种子，并选了尺寸与张数
    fireEvent.changeText(screen.getByTestId('gen-prompt'), '米色风衣配深色西裤')
    fireEvent.changeText(screen.getByTestId('gen-negative'), '模糊、多余手指')
    fireEvent.changeText(screen.getByTestId('gen-seed'), '42')
    fireEvent.press(screen.getByTestId('gen-size-portrait'))
    fireEvent.press(screen.getByTestId('gen-count-2'))
    expect(screen.getByText('开始生成 2 张')).toBeTruthy()

    fireEvent.press(screen.getByText('重新加载'))
    await waitFor(() => expect(screen.getByTestId('gen-model-z_image_int8')).toBeTruthy())

    // 用户已填字段一项不丢
    expect(screen.getByTestId('gen-prompt').props.value).toBe('米色风衣配深色西裤')
    expect(screen.getByTestId('gen-negative').props.value).toBe('模糊、多余手指')
    expect(screen.getByTestId('gen-seed').props.value).toBe('42')
    expect(screen.getByTestId('gen-size-portrait').props.accessibilityState).toEqual({
      selected: true,
    })
    expect(screen.getByTestId('gen-count-2').props.accessibilityState).toEqual({ selected: true })
    expect(screen.getByText('开始生成 2 张')).toBeTruthy()
    // 首次拿到档位目录：默认选中第一个文生图档位
    expect(screen.getByTestId('gen-model-z_image_int8').props.accessibilityState).toEqual({
      selected: true,
    })
  })

  it('重试仍失败：已填内容保留，不逼用户重填', async () => {
    api.fetchGenerateModelSpecs.mockRejectedValue(new Error('still down'))

    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByText('重新加载')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.press(screen.getByText('重新加载'))

    await waitFor(() => expect(api.fetchGenerateModelSpecs).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('gen-prompt').props.value).toBe('白色连衣裙')
  })

  it('首次正常加载：默认选中第一个文生图档位，尺寸/张数/描述保持默认值', async () => {
    await renderReady()

    expect(screen.getByTestId('gen-model-z_image_int8').props.accessibilityState).toEqual({
      selected: true,
    })
    expect(screen.getByTestId('gen-size-square').props.accessibilityState).toEqual({
      selected: true,
    })
    expect(screen.getByTestId('gen-count-1').props.accessibilityState).toEqual({ selected: true })
    expect(screen.getByTestId('gen-prompt').props.value).toBe('')
    expect(screen.getByTestId('gen-negative').props.value).toBe('')
    expect(screen.getByTestId('gen-seed').props.value).toBe('')
  })

  it('空档位列表：填了描述也无法提交，提示需要选择档位', async () => {
    api.fetchGenerateModelSpecs.mockResolvedValue(specs([]))
    await renderReady()

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('没能提交', '请选择一个出图档位'),
    )
    expect(api.submitGenerateRun).not.toHaveBeenCalled()
    expect(mockReplace).not.toHaveBeenCalled()
  })
})

describe('表单校验与请求体', () => {
  it('种子非法（非数字）被前端拦截，不调用提交接口', async () => {
    await renderReady()

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.changeText(screen.getByTestId('gen-seed'), 'abc')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith(
        '没能提交',
        '种子必须是 0 或正整数（0=随机）',
      ),
    )
    expect(api.submitGenerateRun).not.toHaveBeenCalled()
  })

  it('固定种子 + 负向描述 + 云端档位：请求体带上 seed/negative/云端 key 与计费', async () => {
    await renderReady()

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '  米色风衣通勤穿搭  ')
    expect(screen.getByText('12/2000 · 描述越具体越稳定')).toBeTruthy()
    fireEvent.changeText(screen.getByTestId('gen-negative'), '  模糊、多余手指  ')
    fireEvent.changeText(screen.getByTestId('gen-seed'), '42')
    fireEvent.press(screen.getByTestId('gen-model-seedream_5_0_flash'))
    fireEvent.press(screen.getByTestId('gen-count-2'))

    expect(screen.getByText('预计花费约 ¥0.24（云端按张计费）')).toBeTruthy()
    expect(screen.getByText('开始生成 2 张')).toBeTruthy()

    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(api.submitGenerateRun).toHaveBeenCalledTimes(1))
    const payload = api.submitGenerateRun.mock.calls[0][0] as Record<string, unknown>
    expect(payload).toMatchObject({
      kind: 't2i',
      prompt: '米色风衣通勤穿搭',
      negative: '模糊、多余手指',
      seed: 42,
      count: 2,
      model_key: 'seedream_5_0_flash',
      width: 1024,
      height: 1024,
    })
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/generate/205'))
  })

  it('后端拒绝但没给 detail：提示通用兜底文案，不跳转', async () => {
    api.submitGenerateRun.mockRejectedValue({})
    await renderReady()

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('没能提交', '提交失败，请稍后重试'),
    )
    expect(mockReplace).not.toHaveBeenCalled()
  })

  it('张数上限由后端 limits 决定：max_count=2 时不渲染 3/4 张选项', async () => {
    api.fetchGenerateModelSpecs.mockResolvedValue(
      specs(
        [
          { key: 'local_model', label: '本机档位' },
          { key: 'cloud_model', label: '云端档位', kind: 't2i', cost_per_image_cny: 1.5 },
        ],
        { ...DEFAULT_LIMITS, max_count: 2 },
      ),
    )
    await renderReady()

    // 缺 kind 的旧档位按 t2i 处理，并默认选中
    expect(screen.getByTestId('gen-model-local_model').props.accessibilityState).toEqual({
      selected: true,
    })
    expect(screen.getByTestId('gen-count-2')).toBeTruthy()
    expect(screen.queryByTestId('gen-count-3')).toBeNull()
    expect(screen.queryByTestId('gen-count-4')).toBeNull()

    fireEvent.press(screen.getByTestId('gen-model-cloud_model'))
    fireEvent.press(screen.getByTestId('gen-count-2'))
    expect(screen.getByText('预计花费约 ¥3.00（云端按张计费）')).toBeTruthy()
  })
})

describe('防重复提交', () => {
  it('提交进行中按钮置忙，重复点击只发一次请求', async () => {
    let resolveSubmit!: (value: { run_id: number; task_id: number }) => void
    api.submitGenerateRun.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSubmit = resolve
      }),
    )
    await renderReady()

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(api.submitGenerateRun).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('gen-submit').props.accessibilityState).toEqual({
      disabled: true,
      busy: true,
    })

    fireEvent.press(screen.getByTestId('gen-submit'))
    expect(api.submitGenerateRun).toHaveBeenCalledTimes(1)

    resolveSubmit({ run_id: 9, task_id: 10 })
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/generate/9'))
  })
})
