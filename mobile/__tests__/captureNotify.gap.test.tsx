/** 采集页（补缺）：上传完成/部分失败/全部失败/取消时的本地通知与提示口径。
 *
 * 既有 `capture.test.tsx` / `capture.persist.test.tsx` 覆盖入队、逐张上传、冷启动恢复；
 * 这里补 12-11 新增的通知调用（成功 / 部分失败 / 全失败 / 取消不通知），以及失败详情重试、
 * 相机权限被拒分支。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import * as ImagePicker from 'expo-image-picker'
import { Image } from 'expo-image'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert } from 'react-native'

const mockRouter = { push: jest.fn(), back: jest.fn(), replace: jest.fn() }

jest.mock('expo-router', () => ({
  useRouter: () => mockRouter,
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return { ...actual, uploadInspirationImage: jest.fn() }
})

jest.mock('../utils/notify', () => ({
  notifyTaskDone: jest.fn(async () => true),
}))

import CaptureScreen from '../app/(tabs)/capture'
import { useInspirationStore } from '../hooks/useInspirations'
import { notifyTaskDone } from '../utils/notify'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as { uploadInspirationImage: jest.Mock }
const notifyMock = notifyTaskDone as jest.Mock
const pickMock = ImagePicker.launchImageLibraryAsync as unknown as jest.Mock
const cameraMock = ImagePicker.launchCameraAsync as unknown as jest.Mock
const photosPermission = ImagePicker.requestMediaLibraryPermissionsAsync as unknown as jest.Mock
const cameraPermission = ImagePicker.requestCameraPermissionsAsync as unknown as jest.Mock

function created(id: string) {
  return { id, file_path: `images/${id}.jpg`, tags: [] }
}

/** 选 n 张图入队，等按钮变成「上传 n 张」 */
async function pick(uris: string[]): Promise<void> {
  pickMock.mockResolvedValue({
    canceled: false,
    assets: uris.map((uri) => ({ uri })),
  })
  render(<CaptureScreen />)
  fireEvent.press(screen.getByText('相册多选'))
  await waitFor(() => expect(screen.getByText(`上传 ${uris.length} 张`)).toBeTruthy())
}

function lastAlert(): [string, string] {
  const calls = (Alert.alert as jest.Mock).mock.calls
  const call = calls[calls.length - 1] as [string, string]
  return [call[0], call[1]]
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  ;(Image as unknown as { loadAsync: jest.Mock }).loadAsync.mockResolvedValue({ width: 1, height: 1 })
  photosPermission.mockResolvedValue({ granted: true })
  cameraPermission.mockResolvedValue({ granted: true })
  useInspirationStore.setState({ items: [], total: 0, page: 1, loading: false })
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  notifyMock.mockResolvedValue(true)
  api.uploadInspirationImage.mockResolvedValue(created('n1'))
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('上传通知口径', () => {
  it('全部成功：发「上传完成」通知，弹窗可跳任务页', async () => {
    api.uploadInspirationImage
      .mockResolvedValueOnce(created('n1'))
      .mockResolvedValueOnce(created('n2'))
    await pick(['file:///a.jpg', 'file:///b.jpg'])

    fireEvent.press(screen.getByText('上传 2 张'))

    await waitFor(() => expect(notifyMock).toHaveBeenCalledTimes(1))
    expect(notifyMock).toHaveBeenCalledWith('上传完成', '2 张已入库，AI 将自动分析标签')
    expect(lastAlert()).toEqual(['上传完成', '2 张已入库，AI 将自动分析标签'])

    const buttons = (Alert.alert as jest.Mock).mock.calls.at(-1)[2] as {
      text: string
      onPress?: () => void
    }[]
    buttons.find((b) => b.text === '查看任务')?.onPress?.()
    expect(mockRouter.push).toHaveBeenCalledWith('/tasks')
  })

  it('部分成功：发「上传结束」通知并报成功/失败张数', async () => {
    api.uploadInspirationImage
      .mockResolvedValueOnce(created('n1'))
      .mockRejectedValueOnce(new Error('网络错误'))
    await pick(['file:///a.jpg', 'file:///b.jpg'])

    fireEvent.press(screen.getByText('上传 2 张'))

    await waitFor(() => expect(notifyMock).toHaveBeenCalledTimes(1))
    expect(notifyMock).toHaveBeenCalledWith('上传结束', '成功 1 张，失败 1 张')
    expect(lastAlert()).toEqual(['部分失败', '成功 1 张，失败 1 张，点失败的可以看原因并重试'])
    expect(screen.getByText('已选 2 · 已完成 1 · 失败 1')).toBeTruthy()
  })

  it('全部失败：仍然通知失败张数，并保留待上传计数', async () => {
    api.uploadInspirationImage.mockRejectedValueOnce(new Error('后端未启动'))
    await pick(['file:///a.jpg'])

    fireEvent.press(screen.getByText('上传 1 张'))

    await waitFor(() => expect(notifyMock).toHaveBeenCalledTimes(1))
    expect(notifyMock).toHaveBeenCalledWith('上传结束', '成功 0 张，失败 1 张')
    expect(lastAlert()).toEqual(['部分失败', '成功 0 张，失败 1 张，点失败的可以看原因并重试'])
    expect(screen.getByText('上传 1 张')).toBeTruthy()
  })

  it('上传中取消：不发完成通知，提示已完成张数', async () => {
    let resolveUpload!: (value: unknown) => void
    api.uploadInspirationImage
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveUpload = resolve
        }),
      )
      .mockResolvedValue(created('n2'))
    await pick(['file:///a.jpg', 'file:///b.jpg'])

    fireEvent.press(screen.getByText('上传 2 张'))
    await waitFor(() => expect(api.uploadInspirationImage).toHaveBeenCalledTimes(1))

    fireEvent.press(screen.getByText('取消'))
    await act(async () => {
      resolveUpload(created('n1'))
    })

    await waitFor(() =>
      expect(lastAlert()).toEqual(['已取消上传', '已完成 1 张，未上传的可以稍后再传']),
    )
    // 取消后剩下的那张不再上传，也不发「上传完成」通知
    expect(api.uploadInspirationImage).toHaveBeenCalledTimes(1)
    expect(notifyMock).not.toHaveBeenCalled()
    expect(screen.getByText('上传 1 张')).toBeTruthy()
  })
})

describe('失败详情与重试、相机权限', () => {
  it('点失败项看原因，点「重试这张」重新上传并通知完成', async () => {
    api.uploadInspirationImage
      .mockRejectedValueOnce(new Error('网络错误'))
      .mockResolvedValueOnce(created('n1'))
    await pick(['file:///a.jpg'])

    fireEvent.press(screen.getByText('上传 1 张'))
    await waitFor(() => expect(screen.getByText('已选 1 · 已完成 0 · 失败 1')).toBeTruthy())

    fireEvent.press(screen.getByLabelText('查看失败原因'))
    expect(screen.getByText('上传失败')).toBeTruthy()
    expect(screen.getByText('网络错误')).toBeTruthy()

    fireEvent.press(screen.getByText('重试这张'))

    await waitFor(() => expect(api.uploadInspirationImage).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(notifyMock).toHaveBeenCalledWith('上传完成', '1 张已入库，AI 将自动分析标签'))
    expect(lastAlert()).toEqual(['上传完成', '1 张已入库，AI 将自动分析标签'])
  })

  it('相机权限被拒时提示，不打开相机', async () => {
    cameraPermission.mockResolvedValueOnce({ granted: false })
    render(<CaptureScreen />)

    fireEvent.press(screen.getAllByText('拍照')[0])

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('权限不足', '请在系统设置中允许使用相机'),
    )
    expect(cameraMock).not.toHaveBeenCalled()
  })
})
