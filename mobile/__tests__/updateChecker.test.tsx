/** 启动检查更新：有新版本才弹、同版本不弹、「暂不」后不再弹。 */

import { render, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert, Linking } from 'react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchAppRelease: jest.fn(),
    getApiBaseUrl: jest.fn(() => 'http://192.168.1.3:18888'),
  }
})

import UpdateChecker, { currentVersionCode } from '../components/UpdateChecker'
import { markChecked, saveDismissedCode } from '../utils/appUpdate'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as { fetchAppRelease: jest.Mock }

const CURRENT = currentVersionCode()

function release(over: Record<string, unknown> = {}) {
  return {
    version: '0.10.0',
    version_code: CURRENT + 1,
    download_url: '/api/app/download?version=0.10.0',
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

describe('UpdateChecker', () => {
  it('发现新版本时弹提示，标题带版本号与说明', async () => {
    render(<UpdateChecker />)

    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const [title, message, buttons] = (Alert.alert as jest.Mock).mock.calls[0] as [
      string,
      string,
      { text: string; onPress?: () => void }[],
    ]
    expect(title).toBe('发现新版本 v0.10.0')
    expect(message).toBe('修复若干问题')
    expect(buttons.map((b) => b.text)).toEqual(['暂不', '去下载'])
  })

  it('点「去下载」打开绝对下载地址', async () => {
    render(<UpdateChecker />)
    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '去下载')?.onPress?.()

    await waitFor(() =>
      expect(Linking.openURL).toHaveBeenCalledWith(
        'http://192.168.1.3:18888/api/app/download?version=0.10.0',
      ),
    )
  })

  it('同版本（或不大于当前）不弹', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ version_code: CURRENT }))

    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())

    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('点过「暂不」的同一版本不再弹', async () => {
    await saveDismissedCode(CURRENT + 1)

    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())

    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('24h 内已检查过就不再请求', async () => {
    await markChecked(Date.now())

    render(<UpdateChecker />)

    // 等待一个宏任务：shouldCheckNow 为 false 时根本不会调接口
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(api.fetchAppRelease).not.toHaveBeenCalled()
  })

  it('后端没有发布清单（null）或接口失败时静默', async () => {
    api.fetchAppRelease.mockResolvedValue(null)
    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())
    expect(Alert.alert).not.toHaveBeenCalled()
  })

  it('发布清单已更新但安装包未就绪时不弹下载提示', async () => {
    api.fetchAppRelease.mockResolvedValue(release({ apk_available: false }))

    render(<UpdateChecker />)
    await waitFor(() => expect(api.fetchAppRelease).toHaveBeenCalled())

    expect(Alert.alert).not.toHaveBeenCalled()
  })
})
