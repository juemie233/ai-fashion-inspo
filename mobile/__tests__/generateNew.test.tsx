/** 新建出图页：档位渲染 / 描述校验 / 提交并跳候选页 / 失败提示。 */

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
    fetchInspirationPage: jest.fn(),
  }
})

import NewGenerateScreen from '../app/generate/new'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchGenerateModelSpecs: jest.Mock
  submitGenerateRun: jest.Mock
  fetchInspirationPage: jest.Mock
}

/** 参考图选择器里的一张素材（图片） */
const REF_ITEM = {
  id: 'a1',
  source_type: 'douyin',
  file_path: 'images/a1.webp',
  thumbnail_path: 'thumbnails/a1.jpg',
  media_type: 'image',
  is_favorite: false,
  created_at: '2026-10-01T00:00:00Z',
  tags: [],
  rating: 0,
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

beforeEach(() => {
  jest.clearAllMocks()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchGenerateModelSpecs.mockResolvedValue({
    items: MODELS,
    limits: { max_count: 4, max_pixels: 1024 * 1024, max_steps: 50 },
  })
  api.submitGenerateRun.mockResolvedValue({ run_id: 205, task_id: 980 })
  api.fetchInspirationPage.mockResolvedValue({ items: [REF_ITEM], total: 1, page: 1, size: 30 })
  useInspirationStore.setState({ apiBaseUrl: 'http://192.168.1.3:18888' })
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('新建出图页', () => {
  it('文生图模式只列 t2i 档位（i2i 档位切到参考图改款才出现），默认选中第一个；云端档位显示单张成本', async () => {
    render(<NewGenerateScreen />)

    await waitFor(() => expect(screen.getByTestId('gen-model-z_image_int8')).toBeTruthy())
    expect(screen.getByTestId('gen-model-seedream_5_0_flash')).toBeTruthy()
    // t2i 模式下不混入 i2i 档位（切到「参考图改款」才出现）
    expect(screen.queryByTestId('gen-model-qwen_2_1_i2i')).toBeNull()
    expect(screen.getByText(/约 ¥0\.12\/张/)).toBeTruthy()
    expect(screen.getByTestId('gen-model-z_image_int8').props.accessibilityState).toEqual({
      selected: true,
    })
  })

  it('描述为空时提交按钮禁用', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-submit')).toBeTruthy())

    fireEvent.press(screen.getByTestId('gen-submit'))
    expect(api.submitGenerateRun).not.toHaveBeenCalled()
  })

  it('写描述 + 选尺寸张数后提交：请求体正确并跳候选页', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-prompt')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '  米色风衣通勤穿搭，全身照  ')
    fireEvent.press(screen.getByTestId('gen-size-portrait'))
    fireEvent.press(screen.getByTestId('gen-count-2'))
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(api.submitGenerateRun).toHaveBeenCalledTimes(1))
    const payload = api.submitGenerateRun.mock.calls[0][0] as Record<string, unknown>
    expect(payload.prompt).toBe('米色风衣通勤穿搭，全身照') // 提交前 trim
    expect(payload.kind).toBe('t2i')
    expect(payload.model_key).toBe('z_image_int8')
    expect(payload.width).toBe(896)
    expect(payload.height).toBe(1152)
    expect(payload.count).toBe(2)

    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/generate/205'))
  })

  it('切到云端档位后提示按张计费', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-model-seedream_5_0_flash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('gen-model-seedream_5_0_flash'))
    fireEvent.press(screen.getByTestId('gen-count-3'))

    expect(screen.getByText(/预计花费约 ¥0\.36/)).toBeTruthy()
  })

  it('后端拒绝时弹中文原因，不跳转', async () => {
    api.submitGenerateRun.mockRejectedValue({
      response: { status: 400, data: { detail: '文生图不接受参考素材' } },
    })
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-prompt')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '白色连衣裙')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, message] = (Alert.alert as jest.Mock).mock.calls[0] as [string, string]
    expect(title).toBe('没能提交')
    expect(message).toContain('文生图不接受参考素材')
    expect(mockReplace).not.toHaveBeenCalled()
  })

  it('切到参考图改款：档位换成 i2i、出现参考图区；切回文生图清空参考图', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-kind-i2i')).toBeTruthy())

    fireEvent.press(screen.getByTestId('gen-kind-i2i'))

    await waitFor(() => expect(screen.getByTestId('gen-model-qwen_2_1_i2i')).toBeTruthy())
    expect(screen.queryByTestId('gen-model-z_image_int8')).toBeNull()
    expect(screen.getByTestId('gen-pick-refs')).toBeTruthy()
    expect(screen.getByText('选参考图（0/3）')).toBeTruthy()

    // 切回文生图：档位回 t2i、参考图区消失
    fireEvent.press(screen.getByTestId('gen-kind-t2i'))
    await waitFor(() => expect(screen.getByTestId('gen-model-z_image_int8')).toBeTruthy())
    expect(screen.queryByTestId('gen-pick-refs')).toBeNull()
  })

  it('i2i：从素材库选参考图后提交，payload 带 kind=i2i 与 reference_ids', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-kind-i2i')).toBeTruthy())
    fireEvent.press(screen.getByTestId('gen-kind-i2i'))
    await waitFor(() => expect(screen.getByTestId('gen-pick-refs')).toBeTruthy())

    fireEvent.press(screen.getByTestId('gen-pick-refs'))
    await waitFor(() => expect(screen.getByTestId('ref-item-a1')).toBeTruthy())
    fireEvent.press(screen.getByTestId('ref-item-a1'))
    fireEvent.press(screen.getByTestId('ref-confirm'))

    await waitFor(() => expect(screen.getByText('选参考图（1/3）')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '按参考图改成白色款')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(api.submitGenerateRun).toHaveBeenCalledTimes(1))
    const payload = api.submitGenerateRun.mock.calls[0][0] as Record<string, unknown>
    expect(payload.kind).toBe('i2i')
    expect(payload.model_key).toBe('qwen_2_1_i2i')
    expect(payload.reference_ids).toEqual(['a1'])
    expect(payload.prompt).toBe('按参考图改成白色款')
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/generate/205'))
  })

  it('i2i 未选参考图：提交被拦并提示需要参考素材', async () => {
    render(<NewGenerateScreen />)
    await waitFor(() => expect(screen.getByTestId('gen-kind-i2i')).toBeTruthy())
    fireEvent.press(screen.getByTestId('gen-kind-i2i'))
    await waitFor(() => expect(screen.getByTestId('gen-prompt')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('gen-prompt'), '按参考图改款')
    fireEvent.press(screen.getByTestId('gen-submit'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, message] = (Alert.alert as jest.Mock).mock.calls[0] as [string, string]
    expect(title).toBe('没能提交')
    expect(message).toContain('至少 1 张参考素材')
    expect(api.submitGenerateRun).not.toHaveBeenCalled()
    expect(mockReplace).not.toHaveBeenCalled()
  })
})
