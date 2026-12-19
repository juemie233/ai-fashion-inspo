/** 本地通知：开关、权限、发送失败降级。 */

import AsyncStorage from '@react-native-async-storage/async-storage'

const mockGetPermissions = jest.fn()
const mockRequestPermissions = jest.fn()
const mockSchedule = jest.fn()
const mockSetChannel = jest.fn()

jest.mock('expo-notifications', () => ({
  getPermissionsAsync: (...args: unknown[]) => mockGetPermissions(...args),
  requestPermissionsAsync: (...args: unknown[]) => mockRequestPermissions(...args),
  scheduleNotificationAsync: (...args: unknown[]) => mockSchedule(...args),
  setNotificationChannelAsync: (...args: unknown[]) => mockSetChannel(...args),
  AndroidImportance: { DEFAULT: 3 },
}))

import {
  ensureNotificationPermission,
  getNotificationPermission,
  notificationsEnabled,
  notifyTaskDone,
  setNotificationsEnabled,
} from '../utils/notify'

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  mockGetPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
  mockRequestPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
  mockSchedule.mockResolvedValue('notif-1')
  mockSetChannel.mockResolvedValue(undefined)
})

describe('通知开关', () => {
  it('默认开启；关闭后写入 0，再读为关闭', async () => {
    expect(await notificationsEnabled()).toBe(true)

    await setNotificationsEnabled(false)
    expect(await notificationsEnabled()).toBe(false)

    await setNotificationsEnabled(true)
    expect(await notificationsEnabled()).toBe(true)
  })
})

describe('权限', () => {
  it('已授权：不再弹权限请求', async () => {
    mockGetPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
    expect(await ensureNotificationPermission()).toBe(true)
    expect(mockRequestPermissions).not.toHaveBeenCalled()
  })

  it('未授权但可询问：请求一次并返回结果', async () => {
    mockGetPermissions.mockResolvedValue({ granted: false, canAskAgain: true })
    mockRequestPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
    expect(await ensureNotificationPermission()).toBe(true)
    expect(mockRequestPermissions).toHaveBeenCalledTimes(1)
  })

  it('用户已拒绝且不再询问：不再弹窗，直接 false', async () => {
    mockGetPermissions.mockResolvedValue({ granted: false, canAskAgain: false })
    expect(await ensureNotificationPermission()).toBe(false)
    expect(mockRequestPermissions).not.toHaveBeenCalled()
  })
})

describe('notifyTaskDone', () => {
  it('正常情况：建渠道并立即发出通知', async () => {
    const sent = await notifyTaskDone('出图完成', '3 张候选图可以挑了')

    expect(sent).toBe(true)
    expect(mockSetChannel).toHaveBeenCalledWith('task-done', expect.any(Object))
    expect(mockSchedule).toHaveBeenCalledWith({
      content: { title: '出图完成', body: '3 张候选图可以挑了', sound: true },
      trigger: null,
    })
  })

  it('开关关闭：不发通知，也不碰权限', async () => {
    await setNotificationsEnabled(false)

    expect(await notifyTaskDone('上传完成', '5 张已入库')).toBe(false)
    expect(mockSchedule).not.toHaveBeenCalled()
    expect(mockGetPermissions).not.toHaveBeenCalled()
  })

  it('没有权限：不发通知', async () => {
    mockGetPermissions.mockResolvedValue({ granted: false, canAskAgain: false })

    expect(await notifyTaskDone('上传完成', '5 张已入库')).toBe(false)
    expect(mockSchedule).not.toHaveBeenCalled()
  })

  it('发送异常被吞掉（通知不能影响主流程）', async () => {
    mockSchedule.mockRejectedValue(new Error('boom'))

    expect(await notifyTaskDone('上传完成', '5 张已入库')).toBe(false)
  })
})

describe('getNotificationPermission（设置页引导用，不弹框）', () => {
  it('已授权 → granted=true, canAskAgain=true', async () => {
    mockGetPermissions.mockResolvedValue({ granted: true, canAskAgain: true })
    expect(await getNotificationPermission()).toEqual({ granted: true, canAskAgain: true })
    expect(mockRequestPermissions).not.toHaveBeenCalled()
  })

  it('用户拒绝且不再询问 → granted=false, canAskAgain=false（设置页显示去系统设置引导）', async () => {
    mockGetPermissions.mockResolvedValue({ granted: false, canAskAgain: false })
    expect(await getNotificationPermission()).toEqual({ granted: false, canAskAgain: false })
    expect(mockRequestPermissions).not.toHaveBeenCalled()
  })

  it('读权限抛异常 → 按未授权处理且不崩溃', async () => {
    mockGetPermissions.mockRejectedValue(new Error('boom'))
    expect(await getNotificationPermission()).toEqual({ granted: false, canAskAgain: true })
  })
})
