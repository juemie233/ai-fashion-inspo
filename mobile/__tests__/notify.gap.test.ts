/** 本地通知（补缺）：前台 handler 注册、权限/渠道/存储异常降级。
 *
 * 既有 `notify.test.ts` 覆盖了「开关读写 + 正常发送 + 失败返回 false」主干；
 * 这里补它没打到的分支：`initNotificationHandler`（真机「通知栏什么都没有」的根因）、
 * 权限/渠道/AsyncStorage 抛异常时的兜底策略（通知绝不能把上传/出图主流程带崩）。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'

const mockGetPermissions = jest.fn()
const mockRequestPermissions = jest.fn()
const mockSchedule = jest.fn()
const mockSetChannel = jest.fn()
const mockSetHandler = jest.fn()

jest.mock('expo-notifications', () => ({
  getPermissionsAsync: (...args: unknown[]) => mockGetPermissions(...args),
  requestPermissionsAsync: (...args: unknown[]) => mockRequestPermissions(...args),
  scheduleNotificationAsync: (...args: unknown[]) => mockSchedule(...args),
  setNotificationChannelAsync: (...args: unknown[]) => mockSetChannel(...args),
  setNotificationHandler: (...args: unknown[]) => mockSetHandler(...args),
  AndroidImportance: { DEFAULT: 3 },
}))

import {
  ensureNotificationPermission,
  initNotificationHandler,
  notificationsEnabled,
  notifyTaskDone,
  setNotificationsEnabled,
} from '../utils/notify'

const ENABLED_KEY = 'app:notifications-enabled'

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  mockGetPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
  mockRequestPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
  mockSchedule.mockResolvedValue('notif-1')
  mockSetChannel.mockResolvedValue(undefined)
  mockSetHandler.mockReturnValue(undefined)
})

describe('initNotificationHandler（前台展示策略）', () => {
  it('注册前台 handler：横幅/列表/声音都开，角标关', async () => {
    initNotificationHandler()

    expect(mockSetHandler).toHaveBeenCalledTimes(1)
    const options = mockSetHandler.mock.calls[0][0] as {
      handleNotification: () => Promise<Record<string, boolean>>
    }
    expect(typeof options.handleNotification).toBe('function')
    await expect(options.handleNotification()).resolves.toEqual({
      shouldShowAlert: true,
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
      shouldSetBadge: false,
    })
  })

  it('重复调用幂等：只覆盖同一个 handler，不抛错', () => {
    expect(() => {
      initNotificationHandler()
      initNotificationHandler()
    }).not.toThrow()
    expect(mockSetHandler).toHaveBeenCalledTimes(2)
    // 每次注册的都是带 handleNotification 的新对象
    expect(mockSetHandler.mock.calls[1][0]).toHaveProperty('handleNotification')
  })

  it('setNotificationHandler 抛异常被吞掉（不能影响 App 启动）', () => {
    mockSetHandler.mockImplementationOnce(() => {
      throw new Error('native module not ready')
    })

    expect(() => initNotificationHandler()).not.toThrow()
  })
})

describe('开关存储异常兜底', () => {
  it('只认字符串 "1" 为开启，其它脏值按关闭处理', async () => {
    expect(await notificationsEnabled()).toBe(true)

    await AsyncStorage.setItem(ENABLED_KEY, '1')
    expect(await notificationsEnabled()).toBe(true)

    await AsyncStorage.setItem(ENABLED_KEY, 'true')
    expect(await notificationsEnabled()).toBe(false)

    await AsyncStorage.setItem(ENABLED_KEY, '0')
    expect(await notificationsEnabled()).toBe(false)
  })

  it('读存储异常时按「开启」处理（宁可多提醒，不静默丢提醒）', async () => {
    ;(AsyncStorage.getItem as jest.Mock).mockRejectedValueOnce(new Error('storage down'))

    await expect(notificationsEnabled()).resolves.toBe(true)
  })

  it('写存储异常被吞掉，不抛给设置页', async () => {
    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))

    await expect(setNotificationsEnabled(false)).resolves.toBeUndefined()
  })
})

describe('权限获取异常', () => {
  it('查询权限抛异常 → 视为无权限，且不再弹请求', async () => {
    mockGetPermissions.mockRejectedValueOnce(new Error('native boom'))

    await expect(ensureNotificationPermission()).resolves.toBe(false)
    expect(mockRequestPermissions).not.toHaveBeenCalled()
  })

  it('请求权限抛异常 → 不崩溃，返回 false', async () => {
    mockGetPermissions.mockResolvedValueOnce({ granted: false, canAskAgain: true })
    mockRequestPermissions.mockRejectedValueOnce(new Error('native boom'))

    await expect(ensureNotificationPermission()).resolves.toBe(false)
  })

  it('用户这次仍拒绝授权（但允许再问）→ false', async () => {
    mockGetPermissions.mockResolvedValueOnce({ granted: false, canAskAgain: true })
    mockRequestPermissions.mockResolvedValueOnce({ granted: false, canAskAgain: true })

    await expect(ensureNotificationPermission()).resolves.toBe(false)
  })
})

describe('notifyTaskDone 的失败兜底', () => {
  it('建渠道失败时退回默认渠道，通知照发', async () => {
    mockSetChannel.mockRejectedValueOnce(new Error('channel failed'))

    await expect(notifyTaskDone('上传完成', '2 张已入库')).resolves.toBe(true)
    expect(mockSchedule).toHaveBeenCalledWith({
      content: { title: '上传完成', body: '2 张已入库', sound: true },
      trigger: null,
    })
  })

  it('权限查询异常时不发通知（返回 false）', async () => {
    mockGetPermissions.mockRejectedValueOnce(new Error('native boom'))

    await expect(notifyTaskDone('上传完成', '2 张已入库')).resolves.toBe(false)
    expect(mockSchedule).not.toHaveBeenCalled()
  })

  it('渠道参数正确且顺序是「先建渠道、再发通知」', async () => {
    await notifyTaskDone('出图完成', '2 张候选图可以挑了')

    expect(mockSetChannel).toHaveBeenCalledWith('task-done', {
      name: '任务完成提醒',
      importance: 3,
      description: '上传、出图、批量操作完成时提醒',
    })
    expect(mockSetChannel.mock.invocationCallOrder[0]).toBeLessThan(
      mockSchedule.mock.invocationCallOrder[0],
    )
  })
})
