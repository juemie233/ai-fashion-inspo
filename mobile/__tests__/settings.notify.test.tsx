/** C 项：通知权限引导（系统通知被关时设置页提示「点这里去开启」，开关打开时也提示）。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert, Linking } from 'react-native'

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
  fetchAppRelease: jest.fn(async () => null),
}))

jest.mock('../utils/clipboard', () => ({
  copyText: jest.fn(async () => ({ ok: true, message: '已复制到剪贴板' })),
  readClipboard: jest.fn(async () => ''),
}))

jest.mock('../utils/notify', () => {
  const actual = jest.requireActual('../utils/notify')
  return {
    ...actual,
    getNotificationPermission: jest.fn(),
    notificationsEnabled: jest.fn(async () => true),
    setNotificationsEnabled: jest.fn(async () => {}),
  }
})

import SettingsScreen from '../app/(tabs)/settings'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const notify = require('../utils/notify') as {
  getNotificationPermission: jest.Mock
  setNotificationsEnabled: jest.Mock
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  notify.getNotificationPermission.mockResolvedValue({ granted: true, canAskAgain: true })
  useInspirationStore.setState({ fetchInspirations: jest.fn(async () => {}) } as never)
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  jest.spyOn(Linking, 'openSettings').mockResolvedValue(undefined as never)
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('通知权限引导（C 项）', () => {
  it('系统通知被关闭：副标题变成「点这里去开启」，点击打开系统设置', async () => {
    notify.getNotificationPermission.mockResolvedValue({ granted: false, canAskAgain: false })

    render(<SettingsScreen />)

    await waitFor(() =>
      expect(screen.getByText('系统里关闭了通知，点这里去开启')).toBeTruthy(),
    )
    fireEvent.press(screen.getByText('系统里关闭了通知，点这里去开启'))

    await waitFor(() => expect(Linking.openSettings).toHaveBeenCalled())
  })

  it('权限已授予：显示正常副标题，不出现引导', async () => {
    render(<SettingsScreen />)

    await waitFor(() =>
      expect(screen.getByText('上传、出图完成时发一条本地通知')).toBeTruthy(),
    )
    expect(screen.queryByText('系统里关闭了通知，点这里去开启')).toBeNull()
  })

  it('权限被关时打开开关：弹「通知权限未开启」并给去设置入口', async () => {
    notify.getNotificationPermission.mockResolvedValue({ granted: false, canAskAgain: false })

    render(<SettingsScreen />)
    await waitFor(() => expect(screen.getByTestId('notify-switch')).toBeTruthy())

    fireEvent(screen.getByTestId('notify-switch'), 'valueChange', true)

    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, , buttons] = (Alert.alert as jest.Mock).mock.calls[0] as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    expect(title).toBe('通知权限未开启')
    // 开关状态仍然写进存储（用户意图保留，权限回来就能用）
    expect(notify.setNotificationsEnabled).toHaveBeenCalledWith(true)

    buttons.find((b) => b.text === '去设置')?.onPress?.()
    expect(Linking.openSettings).toHaveBeenCalled()
  })
})
