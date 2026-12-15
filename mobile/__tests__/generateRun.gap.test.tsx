/** 出图候选页（补缺）：轮询自动刷新、完成/失败本地通知、异常态重试与兜底文案。
 *
 * 既有 `generate.test.tsx` / `generate.confirm.test.tsx` 覆盖了渲染、全屏预览、勾选入库、
 * 丢弃整批与失败态；这里补 12-11 后新增的「每 3 秒轮询 + 只通知一次」逻辑，
 * 以及长按选择、跳过原因去重、后端没给 detail 时的兜底等边界。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

const mockParams = { id: '7' }
const mockRouter = { push: jest.fn(), back: jest.fn(), replace: jest.fn() }

jest.mock('expo-router', () => ({
  useLocalSearchParams: () => mockParams,
  useRouter: () => mockRouter,
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchGenerateRun: jest.fn(),
    fetchGenerateModelLabels: jest.fn(),
    confirmGenerateCandidates: jest.fn(),
    discardGenerateRun: jest.fn(),
  }
})

jest.mock('../utils/notify', () => ({
  notifyTaskDone: jest.fn(async () => true),
}))

import GenerateRunScreen from '../app/generate/[id]'
import { notifyTaskDone } from '../utils/notify'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchGenerateRun: jest.Mock
  fetchGenerateModelLabels: jest.Mock
  confirmGenerateCandidates: jest.Mock
  discardGenerateRun: jest.Mock
}
const notifyMock = notifyTaskDone as jest.Mock

const RUN = {
  id: 7,
  kind: 't2i',
  model_key: 'qwen_2_1_uc_i2i',
  status: 'done',
  prompt: '白色连衣裙',
  negative: null,
  total: 2,
  done: 2,
  failed: 0,
  imported_count: 0,
  files_missing: false,
  created_at: '2026-12-11T00:00:00Z',
}

function candidate(index: number, imported = false) {
  return {
    filename: `img_${index}.png`,
    index,
    seed: 100 + index,
    size_bytes: 1024,
    imported,
    url: `/api/generate/runs/7/candidates/img_${index}.png`,
  }
}

function detail(
  status = 'done',
  over: Record<string, unknown> = {},
  candidates = [candidate(1), candidate(2)],
) {
  return { run: { ...RUN, status, ...over }, candidates }
}

/** 推进 fake timers 并把紧随其后的 promise 微任务冲干净 */
async function tick(ms: number): Promise<void> {
  await act(async () => {
    jest.advanceTimersByTime(ms)
    await Promise.resolve()
  })
}

/** 仅冲微任务（不推进定时器）：用于等首次加载落定 */
async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve()
  })
}

async function renderReady(): Promise<void> {
  render(<GenerateRunScreen />)
  await waitFor(() => expect(screen.getByTestId('candidate-1')).toBeTruthy())
}

function lastAlert(): [string, string] {
  const calls = (Alert.alert as jest.Mock).mock.calls
  const call = calls[calls.length - 1] as [string, string]
  return [call[0], call[1]]
}

beforeEach(() => {
  jest.clearAllMocks()
  mockParams.id = '7'
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchGenerateRun.mockResolvedValue(detail())
  api.fetchGenerateModelLabels.mockResolvedValue({})
  notifyMock.mockResolvedValue(true)
})

afterEach(() => {
  jest.restoreAllMocks()
  jest.useRealTimers()
})

describe('轮询自动刷新与完成通知', () => {
  it('running 时每 3 秒自动刷新，变 done 后通知一次并停止轮询', async () => {
    jest.useFakeTimers()
    api.fetchGenerateRun
      .mockResolvedValueOnce(detail('running', { done: 0 }, []))
      .mockResolvedValue(detail('done', {}, [candidate(1), candidate(2)]))

    render(<GenerateRunScreen />)
    await flush()

    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(1)
    expect(screen.getByText('正在生成中')).toBeTruthy()
    expect(notifyMock).not.toHaveBeenCalled()

    await tick(3000)

    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(2)
    expect(notifyMock).toHaveBeenCalledTimes(1)
    expect(notifyMock).toHaveBeenCalledWith('出图完成', '2 张候选图可以挑了')
    expect(screen.getByTestId('candidate-1')).toBeTruthy()

    // 完成后定时器已清理：再等 9 秒不发请求、也不重复通知
    await tick(9000)
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(2)
    expect(notifyMock).toHaveBeenCalledTimes(1)
  })

  it('queued → queued → done：中途多次轮询只在完成时通知一次', async () => {
    jest.useFakeTimers()
    api.fetchGenerateRun
      .mockResolvedValueOnce(detail('queued', { done: 0 }, []))
      .mockResolvedValueOnce(detail('running', { done: 1 }, [candidate(1)]))
      .mockResolvedValue(detail('done', {}, [candidate(1), candidate(2)]))

    render(<GenerateRunScreen />)
    await flush()
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(1)

    await tick(3000)
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(2)
    expect(notifyMock).not.toHaveBeenCalled()

    await tick(3000)
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(3)
    expect(notifyMock).toHaveBeenCalledTimes(1)
    expect(notifyMock).toHaveBeenCalledWith('出图完成', '2 张候选图可以挑了')
  })

  it('running → failed：带上后端失败原因通知一次', async () => {
    jest.useFakeTimers()
    api.fetchGenerateRun
      .mockResolvedValueOnce(detail('running', { done: 0 }, []))
      .mockResolvedValue(
        detail('failed', { error: 'ComfyUI 未启动：请先启动 ComfyUI 后重试' }, []),
      )

    render(<GenerateRunScreen />)
    await flush()
    await tick(3000)

    expect(notifyMock).toHaveBeenCalledTimes(1)
    expect(notifyMock).toHaveBeenCalledWith(
      '出图失败',
      'ComfyUI 未启动：请先启动 ComfyUI 后重试',
    )
    expect(screen.getByText('这个批次生成失败了')).toBeTruthy()
    expect(screen.getByText(/ComfyUI 未启动/)).toBeTruthy()
  })

  it('running → failed 但后端没给 error：通知用可操作兜底文案', async () => {
    jest.useFakeTimers()
    api.fetchGenerateRun
      .mockResolvedValueOnce(detail('running', { done: 0 }, []))
      .mockResolvedValue(detail('failed', { error: null }, []))

    render(<GenerateRunScreen />)
    await flush()
    await tick(3000)

    expect(notifyMock).toHaveBeenCalledWith('出图失败', '可回到出图页查看失败原因')
    expect(screen.getByText('请确认电脑上的 ComfyUI 已启动，然后重新提交')).toBeTruthy()
  })

  it('打开时批次已经完成：不补发通知、也不轮询', async () => {
    jest.useFakeTimers()
    api.fetchGenerateRun.mockResolvedValue(detail('done'))

    render(<GenerateRunScreen />)
    await flush()
    expect(screen.getByTestId('candidate-1')).toBeTruthy()

    await tick(6000)
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(1)
    expect(notifyMock).not.toHaveBeenCalled()
  })
})

describe('加载失败与兜底', () => {
  it('首次加载失败显示错误态与重试；点重试后成功渲染候选图', async () => {
    api.fetchGenerateRun.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(detail())

    render(<GenerateRunScreen />)
    await waitFor(() => expect(screen.getByText('加载失败')).toBeTruthy())
    expect(screen.getByText('请检查网络或后端服务')).toBeTruthy()

    fireEvent.press(screen.getByTestId('retry-button'))
    await waitFor(() => expect(screen.getByTestId('candidate-1')).toBeTruthy())
    expect(api.fetchGenerateRun).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('加载失败')).toBeNull()
  })

  it('批次 id 非法：不发请求，直接显示错误态', async () => {
    mockParams.id = 'abc'

    render(<GenerateRunScreen />)

    await waitFor(() => expect(screen.getByText('加载失败')).toBeTruthy())
    expect(api.fetchGenerateRun).not.toHaveBeenCalled()
  })

  it('档位名接口失败不影响详情：回退内置兜底表；缺 done/total 时按候选数展示', async () => {
    api.fetchGenerateModelLabels.mockRejectedValue(new Error('labels down'))
    api.fetchGenerateRun.mockResolvedValue({
      run: {
        ...RUN,
        model_key: 'brand_new_model',
        prompt: '',
        negative: null,
        done: undefined,
        total: undefined,
        imported_count: 0,
      },
      candidates: [candidate(1), candidate(2)],
    })

    render(<GenerateRunScreen />)
    await waitFor(() => expect(screen.getByText('brand_new_model')).toBeTruthy())

    expect(screen.getByText('（无描述）')).toBeTruthy()
    expect(screen.queryByText(/负面词/)).toBeNull()
    expect(screen.getByText('2/2 张')).toBeTruthy()
  })

  it('后端给了档位展示名时优先用后端的（覆盖内置兜底）', async () => {
    api.fetchGenerateModelLabels.mockResolvedValue({ qwen_2_1_uc_i2i: 'Qwen 2.1 图生图（云端）' })

    render(<GenerateRunScreen />)

    await waitFor(() => expect(screen.getByText('Qwen 2.1 图生图（云端）')).toBeTruthy())
    expect(screen.queryByText('Qwen 2.1 图生图（未审查）')).toBeNull()
  })
})

describe('选择模式与长按', () => {
  it('长按未入库候选：进入选择模式并勾选，不打开全屏预览', async () => {
    await renderReady()

    fireEvent(screen.getByTestId('candidate-1'), 'longPress')

    expect(screen.getByText('退出选择')).toBeTruthy()
    expect(screen.getByText('已选 1 张')).toBeTruthy()
    expect(screen.queryByText('双指缩放 · 双击放大 · 点按隐藏按钮')).toBeNull()
  })

  it('长按已入库候选或选择模式下长按：不产生勾选变化', async () => {
    api.fetchGenerateRun.mockResolvedValue(
      detail('done', {}, [candidate(1), candidate(2), candidate(3, true)]),
    )
    await renderReady()

    // 已入库的候选不能通过长按进入选择模式
    fireEvent(screen.getByTestId('candidate-3'), 'longPress')
    expect(screen.queryByText(/已选/)).toBeNull()

    fireEvent.press(screen.getByTestId('toggle-select'))
    fireEvent(screen.getByTestId('candidate-1'), 'longPress')
    expect(screen.getByText('已选 0 张')).toBeTruthy()
  })

  it('选择模式下再点已选候选可取消勾选，按钮回到禁用', async () => {
    await renderReady()
    fireEvent.press(screen.getByTestId('toggle-select'))

    fireEvent.press(screen.getByTestId('candidate-1'))
    expect(screen.getByText('已选 1 张')).toBeTruthy()
    expect(screen.getByTestId('confirm-import').props.accessibilityState?.disabled).toBe(false)

    fireEvent.press(screen.getByTestId('candidate-1'))
    expect(screen.getByText('已选 0 张')).toBeTruthy()
    expect(screen.getByTestId('confirm-import').props.accessibilityState?.disabled).toBe(true)
  })
})

describe('入库/丢弃的异常与兜底', () => {
  it('跳过原因去重，空原因不拼出多余分隔符', async () => {
    api.confirmGenerateCandidates.mockResolvedValue({
      imported: 1,
      skipped: 2,
      ids: ['a'],
      skipped_items: [
        { filename: 'img_2.png', reason: '已存在（内容重复）' },
        { filename: 'img_3.png', reason: '已存在（内容重复）' },
        { filename: 'img_4.png', reason: '' },
      ],
    })
    await renderReady()

    fireEvent.press(screen.getByTestId('toggle-select'))
    fireEvent.press(screen.getByTestId('candidate-1'))
    fireEvent.press(screen.getByTestId('confirm-import'))

    await waitFor(() =>
      expect(lastAlert()).toEqual(['已入库', '入库 1 张\n跳过 2 张：已存在（内容重复）']),
    )
  })

  it('跳过项全部没给原因时只报数量，不出现空冒号', async () => {
    api.confirmGenerateCandidates.mockResolvedValue({
      imported: 1,
      skipped: 1,
      ids: ['a'],
      skipped_items: [{ filename: 'img_2.png', reason: '' }],
    })
    await renderReady()

    fireEvent.press(screen.getByTestId('toggle-select'))
    fireEvent.press(screen.getByTestId('candidate-1'))
    fireEvent.press(screen.getByTestId('confirm-import'))

    await waitFor(() => expect(lastAlert()).toEqual(['已入库', '入库 1 张\n跳过 1 张']))
  })

  it('入库失败且后端没给可读 detail（网络异常）时给出通用提示', async () => {
    api.confirmGenerateCandidates.mockRejectedValue(new Error('Network Error'))
    await renderReady()

    fireEvent.press(screen.getByTestId('toggle-select'))
    fireEvent.press(screen.getByTestId('candidate-1'))
    fireEvent.press(screen.getByTestId('confirm-import'))

    await waitFor(() => expect(lastAlert()).toEqual(['入库失败', '请检查网络或后端服务']))
  })

  it('丢弃失败且 detail 不是字符串时给出通用提示，不返回上一页', async () => {
    api.discardGenerateRun.mockRejectedValue({
      response: { status: 500, data: { detail: { code: 'internal' } } },
    })
    await renderReady()

    fireEvent.press(screen.getByTestId('discard-run'))
    const call = (Alert.alert as jest.Mock).mock.calls.at(-1) as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    const confirm = call[2].find((b) => b.text === '丢弃')
    await act(async () => {
      confirm?.onPress?.()
    })

    await waitFor(() => expect(lastAlert()).toEqual(['丢弃失败', '请稍后重试']))
    expect(mockRouter.back).not.toHaveBeenCalled()
  })
})
