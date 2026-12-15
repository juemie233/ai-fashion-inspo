/** 上传队列持久化（补缺）：存储读写失败兜底与本地文件探测超时。
 *
 * 既有 `uploadQueue.test.ts` 覆盖结构规整、落盘取舍与探测成功/失败；
 * 这里补它没打到的分支：缺 addedAt/空错误串的脏数据、AsyncStorage 读写失败、
 * 3 秒探测超时（不能让恢复流程无限挂起）。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import { Image } from 'expo-image'
import {
  clearUploadQueue,
  loadUploadQueue,
  normalizeRestoredQueue,
  probeLocalFile,
  saveUploadQueue,
  type UploadQueueItem,
} from '../utils/uploadQueue'

const STORAGE_KEY = 'upload:queue'
const loadAsync = Image.loadAsync as unknown as jest.Mock

function item(uri: string, over: Partial<UploadQueueItem> = {}): UploadQueueItem {
  return { uri, status: 'pending', progress: 0, addedAt: 1, ...over }
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  loadAsync.mockResolvedValue({ width: 1, height: 1 })
})

describe('normalizeRestoredQueue 脏数据补充', () => {
  it('缺 addedAt 按 0 处理并排在最前；空错误串清成 undefined；未知状态降级 pending', () => {
    const restored = normalizeRestoredQueue([
      { uri: 'file:///b.jpg', status: 'error', error: '', addedAt: 5 },
      { uri: 'file:///a.jpg', status: 'error' },
      { uri: 'file:///c.jpg', status: 'weird', error: '历史错误' },
    ])

    expect(restored.map((i) => i.uri)).toEqual([
      'file:///a.jpg',
      'file:///c.jpg',
      'file:///b.jpg',
    ])
    expect(restored[0]).toMatchObject({ status: 'error', error: undefined, addedAt: 0 })
    expect(restored[1]).toMatchObject({ status: 'pending', error: '历史错误' })
    expect(restored[2]).toMatchObject({ status: 'error', error: undefined, addedAt: 5 })
  })
})

describe('AsyncStorage 异常兜底', () => {
  it('读队列失败（存储异常）→ 空数组，页面按无恢复处理', async () => {
    ;(AsyncStorage.getItem as jest.Mock).mockRejectedValueOnce(new Error('storage down'))

    await expect(loadUploadQueue()).resolves.toEqual([])
  })

  it('写队列失败被吞掉，不打断上传主流程', async () => {
    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))

    await expect(saveUploadQueue([item('file:///a.jpg')])).resolves.toBeUndefined()
  })

  it('clearUploadQueue 删除存储键；删除失败也静默', async () => {
    await AsyncStorage.setItem(STORAGE_KEY, '[]')
    await clearUploadQueue()
    expect(await AsyncStorage.getItem(STORAGE_KEY)).toBeNull()

    ;(AsyncStorage.removeItem as jest.Mock).mockRejectedValueOnce(new Error('disk error'))
    await expect(clearUploadQueue()).resolves.toBeUndefined()
  })
})

describe('probeLocalFile 超时', () => {
  it('解码 3 秒未返回：判为文件不存在，不无限挂起恢复流程', async () => {
    jest.useFakeTimers()
    loadAsync.mockReturnValueOnce(new Promise(() => {}))

    const pending = probeLocalFile('file:///slow.jpg')
    await jest.advanceTimersByTimeAsync(3000)

    await expect(pending).resolves.toBe(false)
  })

  it('解码在超时前完成：返回 true 并清掉定时器', async () => {
    jest.useFakeTimers()
    loadAsync.mockResolvedValueOnce({ width: 10, height: 10 })

    await expect(probeLocalFile('file:///ok.jpg')).resolves.toBe(true)
    expect(jest.getTimerCount()).toBe(0)
  })
})
