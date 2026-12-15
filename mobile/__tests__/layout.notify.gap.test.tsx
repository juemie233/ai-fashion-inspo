/** 根布局启动接线（补缺）：注册前台通知 handler + 恢复后端地址只做一次。
 *
 * 真机踩坑：`setNotificationHandler` 不注册，App 在前台时通知调用成功但通知栏什么都没有。
 * 这里锁住「根布局一挂载就注册」以及「注册失败不能拖垮 App 启动」。
 */

import { render, waitFor } from '@testing-library/react-native'

const mockSetHandler = jest.fn()
const mockInit = jest.fn(async () => {})

jest.mock('expo-notifications', () => ({
  setNotificationHandler: (...args: unknown[]) => mockSetHandler(...args),
  AndroidImportance: { DEFAULT: 3 },
}))

jest.mock('expo-router', () => {
  const React = require('react')
  const Stack = ({ children }: { children?: unknown }) =>
    React.createElement(React.Fragment, null, children)
  Stack.Screen = () => null
  return { Stack }
})

jest.mock('expo-status-bar', () => ({ StatusBar: () => null }))

jest.mock('react-native-gesture-handler', () => {
  const React = require('react')
  return {
    GestureHandlerRootView: ({ children }: { children?: unknown }) =>
      React.createElement(React.Fragment, null, children),
  }
})

jest.mock('react-native-safe-area-context', () => {
  const React = require('react')
  return {
    SafeAreaProvider: ({ children }: { children?: unknown }) =>
      React.createElement(React.Fragment, null, children),
  }
})

jest.mock('../hooks/useTheme', () => {
  const React = require('react')
  return {
    ThemeProvider: ({ children }: { children?: unknown }) =>
      React.createElement(React.Fragment, null, children),
    useTheme: () => ({
      mode: 'light',
      color: {
        bgPage: '#ffffff',
        bgSurface: '#ffffff',
        textPrimary: '#111111',
        textSecondary: '#555555',
        brandFill: '#4f46e5',
      },
    }),
  }
})

jest.mock('../hooks/useInspirations', () => ({
  useInspirationStore: { getState: () => ({ init: mockInit }) },
}))

jest.mock('../components/ErrorBoundary', () => ({
  __esModule: true,
  default: ({ children }: { children?: unknown }) => children ?? null,
}))
jest.mock('../components/ShareIntentBridge', () => ({ __esModule: true, default: () => null }))
jest.mock('../components/UpdateChecker', () => ({ __esModule: true, default: () => null }))

import RootLayout from '../app/_layout'

beforeEach(() => {
  jest.clearAllMocks()
  mockSetHandler.mockReturnValue(undefined)
})

describe('RootLayout 启动接线', () => {
  it('一挂载就注册前台通知 handler，并初始化 store 一次', async () => {
    render(<RootLayout />)

    await waitFor(() => expect(mockSetHandler).toHaveBeenCalledTimes(1))
    expect(mockInit).toHaveBeenCalledTimes(1)

    const options = mockSetHandler.mock.calls[0][0] as {
      handleNotification: () => Promise<Record<string, boolean>>
    }
    // 前台也展示（横幅 + 通知列表），否则用户看着进度条却收不到提醒
    await expect(options.handleNotification()).resolves.toMatchObject({
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
    })
  })

  it('注册 handler 抛异常时 App 仍能启动（错误被吞，init 照常执行）', async () => {
    mockSetHandler.mockImplementationOnce(() => {
      throw new Error('native module not ready')
    })

    expect(() => render(<RootLayout />)).not.toThrow()
    await waitFor(() => expect(mockInit).toHaveBeenCalledTimes(1))
  })

  it('重渲染不会重复初始化（effect 只跑一次，避免冷启动重复拉列表）', async () => {
    const { rerender } = render(<RootLayout />)
    await waitFor(() => expect(mockInit).toHaveBeenCalledTimes(1))

    rerender(<RootLayout />)

    expect(mockInit).toHaveBeenCalledTimes(1)
    expect(mockSetHandler).toHaveBeenCalledTimes(1)
  })
})
