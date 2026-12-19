/** 设置页（补缺）：任务完成提醒开关 + 手动检查更新的全部分支。
 *
 * 既有 `settings.p1.test.tsx` 覆盖 API Key / 地址复制粘贴 / 缓存；这里补 12-11 新增的
 * 通知开关（AsyncStorage 持久化）与「检查更新」行（未配置 / 最新 / 发现新版 / 异常 /
 * 下载地址打不开 / 检查中），并验证通知模块读失败时的默认开启行为。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert, Linking } from 'react-native'

// 通知模块只用到开关读写（AsyncStorage）；mock 掉 expo-notifications 避免 Expo Go 警告噪音
jest.mock('expo-notifications', () => ({
  AndroidImportance: { DEFAULT: 3 },
  // C 项权限引导会读 getPermissionsAsync：默认已授权，否则副标题会变成引导文案
  getPermissionsAsync: jest.fn(async () => ({ granted: true, canAskAgain: true })),
}))

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn(), replace: jest.fn() }),
  useLocalSearchParams: () => ({}),
  useFocusEffect: (cb: () => void) => {
    const { useEffect } = require('react')
    useEffect(cb, [cb])
  },
}))

jest.mock('../services/api', () => ({
  getApiBaseUrl: jest.fn(() => 'http://192.168.31.142:18888'),
  getApiKey: jest.fn(() => ''),
  loadApiBaseUrl: jest.fn(async () => 'http://192.168.31.142:18888'),
  loadApiKey: jest.fn(async () => ''),
  saveApiBaseUrl: jest.fn(async () => {}),
  saveApiKey: jest.fn(async () => {}),
  testApiConnection: jest.fn(async () => ({ ok: true, message: '连接成功' })),
  fetchAppRelease: jest.fn(),
}))

import SettingsScreen from '../app/(tabs)/settings'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchAppRelease: jest.Mock
  getApiBaseUrl: jest.Mock
}

const NOTIFY_KEY = 'app:notifications-enabled'
const CURRENT_VERSION_CODE = 35
const CURRENT_VERSION = '0.10.0'

function release(over: Record<string, unknown> = {}) {
  return {
    version: '0.11.0',
    version_code: CURRENT_VERSION_CODE + 1,
    download_url: '/api/app/download?version=0.11.0',
    apk_available: true,
    notes: '修复若干问题',
    ...over,
  }
}

async function renderReady(): Promise<void> {
  render(<SettingsScreen />)
  await waitFor(() => expect(screen.getByTestId('api-url-input').props.value).toBeTruthy())
}

function lastAlert(): [string, string] {
  const calls = (Alert.alert as jest.Mock).mock.calls
  const call = calls[calls.length - 1] as [string, string]
  return [call[0], call[1]]
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  api.getApiBaseUrl.mockReturnValue('http://192.168.31.142:18888')
  api.fetchAppRelease.mockResolvedValue(null)
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  jest.spyOn(Linking, 'openURL').mockResolvedValue(true as never)
  useInspirationStore.setState({ fetchInspirations: jest.fn(async () => {}) } as never)
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('任务完成提醒开关', () => {
  it('默认开启（没有存储键时开关为开）', async () => {
    await renderReady()

    expect(screen.getByRole('switch').props.value).toBe(true)
    expect(screen.getByText('任务完成提醒')).toBeTruthy()
    expect(screen.getByText('上传、出图完成时发一条本地通知')).toBeTruthy()
  })

  it('存储为 0 时回显关闭', async () => {
    await AsyncStorage.setItem(NOTIFY_KEY, '0')
    await renderReady()

    await waitFor(() => expect(screen.getByRole('switch').props.value).toBe(false))
  })

  it('关闭开关写入 0 并即时更新 UI；再打开写回 1', async () => {
    await renderReady()
    const sw = screen.getByRole('switch')
    expect(sw.props.value).toBe(true)

    fireEvent(sw, 'change', { nativeEvent: { value: false } })

    expect(screen.getByRole('switch').props.value).toBe(false)
    await waitFor(async () => expect(await AsyncStorage.getItem(NOTIFY_KEY)).toBe('0'))

    fireEvent(screen.getByRole('switch'), 'change', { nativeEvent: { value: true } })

    expect(screen.getByRole('switch').props.value).toBe(true)
    await waitFor(async () => expect(await AsyncStorage.getItem(NOTIFY_KEY)).toBe('1'))
  })

  it('读取开关失败时按默认开启回显（不把提醒静默关掉）', async () => {
    ;(AsyncStorage.getItem as jest.Mock).mockRejectedValueOnce(new Error('storage down'))
    await renderReady()

    expect(screen.getByRole('switch').props.value).toBe(true)
  })

  it('异步回读未落定前用户已切换开关：旧读取不覆盖用户选择（开关不回弹）', async () => {
    let resolveRead!: (value: string | null) => void
    ;(AsyncStorage.getItem as jest.Mock).mockImplementationOnce(
      () =>
        new Promise<string | null>((resolve) => {
          resolveRead = resolve
        }),
    )
    await renderReady()

    // 存储里原本是「开」的读取还挂起，用户先把开关关掉
    fireEvent(screen.getByRole('switch'), 'change', { nativeEvent: { value: false } })
    expect(screen.getByRole('switch').props.value).toBe(false)
    await waitFor(async () => expect(await AsyncStorage.getItem(NOTIFY_KEY)).toBe('0'))

    // 旧读取此刻才返回「开」：不能把用户刚关掉的开关覆盖回 true
    await act(async () => {
      resolveRead('1')
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(screen.getByRole('switch').props.value).toBe(false)
    expect(await AsyncStorage.getItem(NOTIFY_KEY)).toBe('0')
  })
})

describe('手动检查更新', () => {
  it('后端未配置发布清单：行内提示，不弹更新窗', async () => {
    api.fetchAppRelease.mockResolvedValue(null)
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() => expect(screen.getByText('后端未配置发布清单')).toBeTruthy())
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('已是最新版本：提示当前版本号，不弹窗', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ version: CURRENT_VERSION, version_code: CURRENT_VERSION_CODE }))
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() =>
      expect(screen.getByText(`已是最新版本 v${CURRENT_VERSION}`)).toBeTruthy(),
    )
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('发现新版本：行内提示 + 弹窗说明 + 下载地址按当前后端地址拼绝对路径', async () => {
    api.fetchAppRelease.mockResolvedValue(release())
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))
    expect(screen.getByText('发现新版本 v0.11.0')).toBeTruthy()

    const [title, message, buttons] = (Alert.alert as jest.Mock).mock.calls[0] as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    expect(title).toBe('发现新版本 v0.11.0')
    expect(message).toContain('修复若干问题')
    expect(message).toContain(
      '下载地址：http://192.168.31.142:18888/api/app/download?version=0.11.0',
    )
    expect(buttons.map((b) => b.text)).toEqual(['稍后', '去下载'])

    buttons.find((b) => b.text === '去下载')?.onPress?.()
    await waitFor(() =>
      expect(Linking.openURL).toHaveBeenCalledWith(
        'http://192.168.31.142:18888/api/app/download?version=0.11.0',
      ),
    )
  })

  it('新版本已发布但安装包未就绪（apk_available=false）：只给行内提示，不弹无法完成的下载窗', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ apk_available: false }))
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() =>
      expect(
        screen.getByText('发现新版本 v0.11.0，但安装包尚未就绪，请稍后再试'),
      ).toBeTruthy(),
    )
    expect(Alert.alert).not.toHaveBeenCalled()
    expect(Linking.openURL).not.toHaveBeenCalled()
  })

  it('同版本且安装包未就绪：仍提示已是最新版本，不误报「安装包尚未就绪」', async () => {
    api.fetchAppRelease.mockResolvedValue(
      release({
        version: CURRENT_VERSION,
        version_code: CURRENT_VERSION_CODE,
        apk_available: false,
      }),
    )
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() =>
      expect(screen.getByText(`已是最新版本 v${CURRENT_VERSION}`)).toBeTruthy(),
    )
    expect(screen.queryByText(/安装包尚未就绪/)).toBeNull()
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('旧后端未返回 apk_available 字段：仍按可更新处理（兼容旧后端）', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ apk_available: undefined }))
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))
    expect(screen.getByText('发现新版本 v0.11.0')).toBeTruthy()
  })

  it('打开浏览器失败：弹可操作提示', async () => {
    api.fetchAppRelease.mockResolvedValue(release())
    ;(Linking.openURL as jest.Mock).mockRejectedValueOnce(new Error('no browser'))
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '去下载')?.onPress?.()

    await waitFor(() =>
      expect(lastAlert()).toEqual(['无法打开下载地址', '请检查后端地址配置后重试']),
    )
  })

  it('接口异常：行内给失败提示，不弹窗', async () => {
    api.fetchAppRelease.mockRejectedValue(new Error('down'))
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))

    await waitFor(() => expect(screen.getByText('检查更新失败，请稍后重试')).toBeTruthy())
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('检查进行中显示「检查中…」，返回后切到结果', async () => {
    let resolveRelease!: (value: unknown) => void
    api.fetchAppRelease.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRelease = resolve
      }),
    )
    await renderReady()

    fireEvent.press(screen.getByText('检查更新'))
    expect(screen.getByText('检查中…')).toBeTruthy()

    await act(async () => {
      resolveRelease(null)
    })

    await waitFor(() => expect(screen.getByText('后端未配置发布清单')).toBeTruthy())
    expect(screen.queryByText('检查中…')).toBeNull()
  })
})
