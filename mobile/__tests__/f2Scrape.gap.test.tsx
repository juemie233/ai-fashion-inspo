/** 抖音采集页（补缺）：提交失败分类、无 task_id 兜底、错误重试、取消全选与空态重扫。
 *
 * 既有 `f2Scrape.test.tsx` 覆盖加载、勾选、全选提醒、正常提交与 Cookie 失效；
 * 这里补提交失败（风控/其它）、`task_id` 缺失时的两种兜底、错误态重试、
 * 错误原文为空的展示，以及全选取消与空态「重新扫描」。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

const mockPush = jest.fn()
const mockReplace = jest.fn()

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, replace: mockReplace, back: jest.fn() }),
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchF2Collects: jest.fn(),
    submitF2CollectionImport: jest.fn(),
  }
})

import F2ScrapeScreen from '../app/scrape/f2'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchF2Collects: jest.Mock
  submitF2CollectionImport: jest.Mock
}

const FOLDERS = [
  { id: '111', name: 'JK 合集', total: 12 },
  { id: '222', name: '通勤穿搭', total: 8 },
]

function collects(folders = FOLDERS) {
  const total = folders.reduce((sum, f) => sum + f.total, 0)
  return {
    folders,
    total_folders: folders.length,
    total_works: total,
    cookie_source: null,
  }
}

async function renderReady(): Promise<void> {
  render(<F2ScrapeScreen />)
  await waitFor(() => expect(screen.getByTestId('f2-folder-111')).toBeTruthy())
}

async function selectFirstAndSubmit(): Promise<void> {
  await renderReady()
  fireEvent.press(screen.getByTestId('f2-folder-111'))
  // 提交是异步的：把 promise 微任务也包进 act，避免 finally 里的 setSubmitting 落在 act 外
  await act(async () => {
    fireEvent.press(screen.getByTestId('f2-submit'))
    await Promise.resolve()
    await Promise.resolve()
  })
}

function lastAlert(): [string, string] {
  const calls = (Alert.alert as jest.Mock).mock.calls
  const call = calls[calls.length - 1] as [string, string]
  return [call[0], call[1]]
}

beforeEach(() => {
  jest.clearAllMocks()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchF2Collects.mockResolvedValue(collects())
  api.submitF2CollectionImport.mockResolvedValue({ task_id: 88 })
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('提交结果兜底', () => {
  it('提交失败（风控）：按分类给出标题 + 提示 + 原文，停留当前页', async () => {
    api.submitF2CollectionImport.mockRejectedValue({
      response: { status: 400, data: { detail: '操作频繁，触发风控，请稍后再试' } },
    })
    await selectFirstAndSubmit()

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))
    const [title, message] = lastAlert()
    expect(title).toBe('抖音接口触发了风控')
    expect(message).toContain('等几分钟再试')
    expect(message).toContain('操作频繁，触发风控，请稍后再试')
    expect(mockReplace).not.toHaveBeenCalled()
  })

  it('只有 import_task_id 时也跳任务详情（后端旧字段兜底）', async () => {
    api.submitF2CollectionImport.mockResolvedValue({ import_task_id: 77 })
    await selectFirstAndSubmit()

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))
    const [title, message, buttons] = (Alert.alert as jest.Mock).mock.calls[0] as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    expect(title).toBe('已提交')
    expect(message).toBe('开始下载 1 个收藏夹，可以在任务详情看进度')
    expect(buttons.map((b) => b.text)).toEqual(['留在这里', '查看任务'])

    buttons.find((b) => b.text === '查看任务')?.onPress?.()
    expect(mockReplace).toHaveBeenCalledWith('/task/77')
  })

  it('没有 task id 但有 message：原样提示后端消息', async () => {
    api.submitF2CollectionImport.mockResolvedValue({ message: '任务已进入队列（#9）' })
    await selectFirstAndSubmit()

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('已提交', '任务已进入队列（#9）'),
    )
    expect(mockReplace).not.toHaveBeenCalled()
  })

  it('既没有 task id 也没有 message：给默认队列提示', async () => {
    api.submitF2CollectionImport.mockResolvedValue({})
    await selectFirstAndSubmit()

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith(
        '已提交',
        '任务已进入队列，可在「后台任务」查看进度',
      ),
    )
    expect(mockReplace).not.toHaveBeenCalled()
  })
})

describe('错误态与空态', () => {
  it('加载失败后点重试：重新扫描并展示收藏夹', async () => {
    api.fetchF2Collects
      .mockRejectedValueOnce(new Error('connection refused'))
      .mockResolvedValueOnce(collects())

    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByText('读取收藏夹失败')).toBeTruthy())

    fireEvent.press(screen.getByTestId('retry-button'))

    await waitFor(() => expect(screen.getByText('JK 合集')).toBeTruthy())
    expect(api.fetchF2Collects).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('读取收藏夹失败')).toBeNull()
  })

  it('错误没有任何原文时不显示「查看详情」（避免空折叠块）', async () => {
    api.fetchF2Collects.mockRejectedValue({})

    render(<F2ScrapeScreen />)

    await waitFor(() => expect(screen.getByText('读取收藏夹失败')).toBeTruthy())
    expect(screen.queryByTestId('f2-raw-toggle')).toBeNull()
  })

  it('空态点「重新扫描」：再次请求，成功后展示清单', async () => {
    api.fetchF2Collects
      .mockResolvedValueOnce(collects([]))
      .mockResolvedValueOnce(collects())

    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByText('没有找到收藏夹')).toBeTruthy())

    fireEvent.press(screen.getByText('重新扫描'))

    await waitFor(() => expect(screen.getByText('JK 合集')).toBeTruthy())
    expect(api.fetchF2Collects).toHaveBeenCalledTimes(2)
  })

  it('全选后再点一次取消全选：清空勾选并撤掉提醒', async () => {
    await renderReady()

    fireEvent.press(screen.getByTestId('f2-select-all'))
    expect(screen.getByText('已选 2 个夹 · 共 20 个作品')).toBeTruthy()
    expect(screen.getByText('取消全选')).toBeTruthy()

    fireEvent.press(screen.getByTestId('f2-select-all'))

    expect(screen.getByText('已选 0 个夹 · 共 0 个作品')).toBeTruthy()
    expect(screen.getByText('全选')).toBeTruthy()
    expect(screen.queryByText(/全选会把不相关的收藏夹/)).toBeNull()
    expect(screen.getByTestId('f2-submit').props.accessibilityState?.disabled).toBe(true)
  })
})
