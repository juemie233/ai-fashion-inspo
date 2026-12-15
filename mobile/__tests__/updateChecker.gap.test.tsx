/** 启动更新检查（补缺）：接口失败静默、下载打开失败兜底、「暂不」持久化、卸载竞态。
 *
 * 既有 `updateChecker.test.tsx` 覆盖了正常弹窗、去下载、同版本、暂不、24h 节流与
 * `apk_available=false`；这里补它没打到的异常与生命周期分支。
 */

import { act, render, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert, Linking } from 'react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchAppRelease: jest.fn(),
    getApiBaseUrl: jest.fn(() => 'http://10.0.0.2:18888'),
  }
})

import UpdateChecker, { currentVersionCode } from '../components/UpdateChecker'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchAppRelease: jest.Mock
  getApiBaseUrl: jest.Mock
}

const CURRENT = currentVersionCode()
const DOWNLOAD_URL = '/api/app/download?version=0.11.0'
const LAST_CHECK_KEY = 'app:update-last-check'
const DISMISSED_KEY = 'app:update-dismissed-code'

function release(over: Record<string, unknown> = {}) {
  return {
    version: '0.11.0',
    version_code: CURRENT + 1,
    download_url: DOWNLOAD_URL,
    apk_available: true,
    notes: '修复若干问题',
    ...over,
  }
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  jest.spyOn(Linking, 'openURL').mockResolvedValue(true as never)
  api.fetchAppRelease.mockResolvedValue(release())
  useInspirationStore.setState({ apiBaseUrl: 'http://192.168.1.3:18888' })
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('UpdateChecker 异常与生命周期', () => {
  it('接口失败（断网/500）静默，不弹窗，也不写「上次检查时间」（下次启动还会重试）', async () => {
    api.fetchAppRelease.mockRejectedValue(new Error('Network Error'))

    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())

    // 让 markChecked 之类的后续微任务跑完，确认确实没有落盘
    await act(async () => {
      await Promise.resolve()
    })
    expect(Alert.alert).not.toHaveBeenCalled()
    expect(await AsyncStorage.getItem(LAST_CHECK_KEY)).toBeNull()
  })

  it('打开浏览器失败时给出可操作提示，而不是静默', async () => {
    jest.spyOn(Linking, 'openURL').mockRejectedValue(new Error('no browser'))

    render(<UpdateChecker />)
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '去下载')?.onPress?.()

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenLastCalledWith(
        '无法打开下载地址',
        '请检查后端地址配置后重试',
      ),
    )
  })

  it('点「暂不」会记住该版本：即使清掉 24h 节流记录，下次也不再弹', async () => {
    render(<UpdateChecker />)
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '暂不')?.onPress?.()
    await waitFor(async () =>
      expect(await AsyncStorage.getItem(DISMISSED_KEY)).toBe(String(CURRENT + 1)),
    )

    // 模拟第二天冷启动：只清「上次检查时间」，保留「暂不」记录
    await AsyncStorage.removeItem(LAST_CHECK_KEY)
    ;(Alert.alert as jest.Mock).mockClear()

    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalledTimes(2))
    await act(async () => {
      await Promise.resolve()
    })
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('未设置自定义后端地址时，用默认地址拼下载链接', async () => {
    useInspirationStore.setState({ apiBaseUrl: '' })

    render(<UpdateChecker />)
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '去下载')?.onPress?.()

    await waitFor(() =>
      expect(Linking.openURL).toHaveBeenCalledWith(
        'http://10.0.0.2:18888/api/app/download?version=0.11.0',
      ),
    )
  })

  it('旧后端没给 apk_available 字段时仍按可更新处理（不能永远不提醒）', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ apk_available: undefined }))

    render(<UpdateChecker />)

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(1))
  })

  it('请求返回前组件已卸载：不再弹窗（alive 守卫）', async () => {
    let resolveRelease!: (value: unknown) => void
    api.fetchAppRelease.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRelease = resolve
      }),
    )

    const { unmount } = render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())
    unmount()

    await act(async () => {
      resolveRelease(release())
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(Alert.alert).not.toHaveBeenCalled()
  })
})
