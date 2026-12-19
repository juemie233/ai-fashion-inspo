/** G 项：小红书采集页 —— 环境状态 / 模式切换 / 提交成功跳任务 / 失败四分类 / 输入校验。 */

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
    fetchSpiderXhsStatus: jest.fn(),
    submitSpiderXhsFetch: jest.fn(),
  }
})

import XhsScrapeScreen from '../app/scrape/xhs'
import { findBareText } from '../test-utils/noBareText'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchSpiderXhsStatus: jest.Mock
  submitSpiderXhsFetch: jest.Mock
}

beforeEach(() => {
  jest.clearAllMocks()
  api.fetchSpiderXhsStatus.mockResolvedValue({ available: true, reasons: [], warnings: [] })
  api.submitSpiderXhsFetch.mockResolvedValue({
    task_id: 42,
    status: 'pending',
    message: '已创建 Spider_XHS 采集任务 #42（search）',
  })
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('小红书采集页（G 项）', () => {
  it('环境就绪：显示就绪文案 + 默认关键词搜索', async () => {
    const utils = render(<XhsScrapeScreen />)

    await waitFor(() => expect(screen.getByText('采集环境就绪')).toBeTruthy())
    expect(api.fetchSpiderXhsStatus).toHaveBeenCalled()
    expect(screen.getByTestId('xhs-mode-search').props.accessibilityState.selected).toBe(true)
    // 裸字符串检查（防原生 Text strings must be rendered within a <Text> 白屏）
    expect(findBareText(utils.toJSON())).toEqual([])
  })

  it('环境未就绪：显示原因与警告', async () => {
    api.fetchSpiderXhsStatus.mockResolvedValue({
      available: false,
      reasons: ['未找到小红书 Cookie：storage/cookies/xhs.txt'],
      warnings: ['未找到 Node.js（Spider_XHS 的 JS 签名脚本需要 Node.js 20+）'],
    })
    render(<XhsScrapeScreen />)

    await waitFor(() => expect(screen.getByText('采集环境未就绪')).toBeTruthy())
    expect(screen.getByText(/未找到小红书 Cookie/)).toBeTruthy()
    expect(screen.getByText(/未找到 Node.js/)).toBeTruthy()
  })

  it('切到「单篇笔记」：输入提示变成链接', async () => {
    render(<XhsScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('xhs-mode-note')).toBeTruthy())

    fireEvent.press(screen.getByTestId('xhs-mode-note'))

    expect(screen.getByPlaceholderText(/笔记链接/)).toBeTruthy()
    expect(screen.getByText('链接')).toBeTruthy()
  })

  it('关键词搜索提交：载荷带 mode/query/limit，Alert 可跳任务详情', async () => {
    render(<XhsScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('xhs-input')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('xhs-input'), '通勤穿搭')
    fireEvent.press(screen.getByTestId('xhs-submit'))

    await waitFor(() =>
      expect(api.submitSpiderXhsFetch).toHaveBeenCalledWith({
        mode: 'search',
        query: '通勤穿搭',
        limit: 20,
      }),
    )
    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, , buttons] = (Alert.alert as jest.Mock).mock.calls[0] as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    expect(title).toBe('已提交')
    buttons.find((b) => b.text === '查看任务')?.onPress?.()
    expect(mockReplace).toHaveBeenCalledWith('/task/42')
  })

  it('提交失败（Cookie 失效）：按 Cookie 分类提示并带原文', async () => {
    api.submitSpiderXhsFetch.mockRejectedValue({
      response: { status: 400, data: { detail: '未找到小红书 Cookie：请先导入' } },
    })
    render(<XhsScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('xhs-input')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('xhs-input'), '通勤穿搭')
    fireEvent.press(screen.getByTestId('xhs-submit'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, message] = (Alert.alert as jest.Mock).mock.calls[0] as [string, string]
    expect(title).toBe('Cookie 失效或未配置')
    expect(message).toContain('重新获取')
    expect(message).toContain('未找到小红书 Cookie')
  })

  it('条数越界：提交前拦截（不调接口）', async () => {
    render(<XhsScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('xhs-input')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('xhs-input'), '通勤穿搭')
    fireEvent.changeText(screen.getByTestId('xhs-limit'), '999')
    fireEvent.press(screen.getByTestId('xhs-submit'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('请检查输入', '采集条数需在 1~200 之间'),
    )
    expect(api.submitSpiderXhsFetch).not.toHaveBeenCalled()
  })

  it('切换采集方式时清空输入（避免关键词被当链接提交）', async () => {
    render(<XhsScrapeScreen />)
    await waitFor(() => expect(screen.getByTestId('xhs-input')).toBeTruthy())

    fireEvent.changeText(screen.getByTestId('xhs-input'), '通勤穿搭')
    fireEvent.press(screen.getByTestId('xhs-mode-note'))

    expect(screen.getByTestId('xhs-input').props.value).toBe('')
  })
})
