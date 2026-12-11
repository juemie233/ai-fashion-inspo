/** 抖音采集页：收藏夹清单 / 勾选 / 全选提醒 / 提交 / 错误分类 / 空态。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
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
  { id: '333', name: '股票', total: 30 },
]

beforeEach(() => {
  jest.clearAllMocks()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchF2Collects.mockResolvedValue({
    folders: FOLDERS,
    total_folders: 3,
    total_works: 50,
    cookie_source: null,
  })
  api.submitF2CollectionImport.mockResolvedValue({ task_id: 88 })
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('抖音采集页', () => {
  it('加载后列出收藏夹与作品数', async () => {
    render(<F2ScrapeScreen />)

    await waitFor(() => expect(screen.getByText('JK 合集')).toBeTruthy())
    expect(screen.getByText('通勤穿搭')).toBeTruthy()
    expect(screen.getByText('12 个')).toBeTruthy()
    expect(screen.getByText('已选 0 个夹 · 共 0 个作品')).toBeTruthy()
  })

  it('勾选一个夹：底部计数跟着变，按钮可用', async () => {
    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('f2-folder-111')).toBeTruthy())

    fireEvent.press(screen.getByTestId('f2-folder-111'))

    expect(screen.getByText('已选 1 个夹 · 共 12 个作品')).toBeTruthy()
    // 复选框状态（读屏能听到）
    expect(screen.getByTestId('f2-folder-111').props.accessibilityState).toEqual({ checked: true })
  })

  it('再点一次同一夹取消勾选', async () => {
    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('f2-folder-111')).toBeTruthy())

    fireEvent.press(screen.getByTestId('f2-folder-111'))
    fireEvent.press(screen.getByTestId('f2-folder-111'))

    expect(screen.getByText('已选 0 个夹 · 共 0 个作品')).toBeTruthy()
  })

  it('全选会把无关收藏夹也选上，并给出醒目提醒', async () => {
    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('f2-select-all')).toBeTruthy())

    fireEvent.press(screen.getByTestId('f2-select-all'))

    expect(screen.getByText('已选 3 个夹 · 共 50 个作品')).toBeTruthy()
    expect(screen.getByText(/全选会把不相关的收藏夹一起下载/)).toBeTruthy()
    expect(screen.getByText('取消全选')).toBeTruthy()
  })

  it('提交：把勾选的 id 交给接口，提示后可跳任务详情', async () => {
    render(<F2ScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('f2-folder-111')).toBeTruthy())

    fireEvent.press(screen.getByTestId('f2-folder-111'))
    fireEvent.press(screen.getByTestId('f2-folder-222'))
    fireEvent.press(screen.getByTestId('f2-submit'))

    await waitFor(() => expect(api.submitF2CollectionImport).toHaveBeenCalledTimes(1))
    const ids = api.submitF2CollectionImport.mock.calls[0][0] as string[]
    expect(ids.sort()).toEqual(['111', '222'])
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith(
      '已提交',
      '开始下载 2 个收藏夹，可以在任务详情看进度',
      expect.any(Array),
    ))

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '查看任务')?.onPress?.()
    expect(mockReplace).toHaveBeenCalledWith('/task/88')
  })

  it('Cookie 失效：给出「抖音登录态失效」，详情可展开原文', async () => {
    api.fetchF2Collects.mockRejectedValue({
      response: { status: 400, data: { detail: '读取收藏夹失败：f2 配置里没有 Cookie' } },
    })

    render(<F2ScrapeScreen />)

    await waitFor(() => expect(screen.getByText('抖音登录态失效')).toBeTruthy())
    fireEvent.press(screen.getByTestId('f2-raw-toggle'))
    expect(screen.getByText(/没有 Cookie/)).toBeTruthy()
  })

  it('没有收藏夹时给空态与重新扫描', async () => {
    api.fetchF2Collects.mockResolvedValue({
      folders: [],
      total_folders: 0,
      total_works: 0,
      cookie_source: null,
    })

    render(<F2ScrapeScreen />)

    await waitFor(() => expect(screen.getByText('没有找到收藏夹')).toBeTruthy())
    expect(screen.getByText('重新扫描')).toBeTruthy()
  })
})
