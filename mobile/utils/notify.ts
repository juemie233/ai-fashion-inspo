/** 本地通知：任务/出图完成时提醒（不需要推服务，全部在本机发）。
 *
 * 为什么需要：上传、出图、批量操作都可能跑几十秒，用户切走去看别的页面时看不到结果。
 * 这里只做「本地立即通知」，不接远程推送——没有服务端推送通道，也不需要。
 *
 * 设计：
 * - 默认开启，设置页可关（存 AsyncStorage，不发任何请求）；
 * - 发送前确保权限（Android 13+ 需要 POST_NOTIFICATIONS，首次会弹系统授权）；
 * - 通知失败永不抛错——通知是锦上添花，不能影响上传/出图主流程。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import * as Notifications from 'expo-notifications'

/**
 * 前台通知处理器（**必须**显式设置）。
 *
 * expo-notifications 默认行为：App 处于前台时不展示通知（交给 App 自己弹 UI）。
 * 我们的场景恰恰是「用户还在 App 里看着进度条」，所以要让通知照常横幅提示；
 * 不设置的话，真机上表现为「调用成功但通知栏什么都没有」。
 *
 * 幂等：重复调用只是覆盖同一个 handler。
 */
export function initNotificationHandler(): void {
  try {
    Notifications.setNotificationHandler({
      handleNotification: async () => ({
        // SDK 52 新旧字段并存：shouldShowAlert 为旧，banner/list 为新
        shouldShowAlert: true,
        shouldShowBanner: true,
        shouldShowList: true,
        shouldPlaySound: true,
        shouldSetBadge: false,
      }),
    })
  } catch {
    // 设置失败就退回「仅后台显示」，不影响主流程
  }
}

/** 开关存储键（默认开：不写这个键 = 开） */
const ENABLED_KEY = 'app:notifications-enabled'
/** Android 通知渠道（id 固定，重装后沿用） */
const CHANNEL_ID = 'task-done'

/** 通知是否开启（默认 true；读失败也按开处理，避免「静默丢了提醒」） */
export async function notificationsEnabled(): Promise<boolean> {
  try {
    const raw = await AsyncStorage.getItem(ENABLED_KEY)
    return raw === null ? true : raw === '1'
  } catch {
    return true
  }
}

/** 设置开关（设置页用） */
export async function setNotificationsEnabled(enabled: boolean): Promise<void> {
  try {
    await AsyncStorage.setItem(ENABLED_KEY, enabled ? '1' : '0')
  } catch {
    // 存不进去最多下次仍按旧值走，不阻塞
  }
}

/** 确保系统通知权限（已授权直接 true；不允许再询问时返回 false，不反复弹窗） */
export async function ensureNotificationPermission(): Promise<boolean> {
  try {
    const current = await Notifications.getPermissionsAsync()
    if (current.granted) return true
    if (current.canAskAgain === false) return false
    const asked = await Notifications.requestPermissionsAsync()
    return Boolean(asked.granted)
  } catch {
    return false
  }
}

/** 系统通知权限快照（不弹框）：设置页据此显示「去系统设置开启」引导 */
export interface NotificationPermission {
  granted: boolean
  canAskAgain: boolean
}

/**
 * 只读查系统通知权限（不弹系统授权框）。
 *
 * 华为（EMUI）等设备不弹 Android 13 的 POST_NOTIFICATIONS 授权框（真机验证踩坑 Q-12），
 * 设置页用这个结果提示用户「系统里关闭了通知，点这里去开启」，而不是默默失败。
 */
export async function getNotificationPermission(): Promise<NotificationPermission> {
  try {
    const status = await Notifications.getPermissionsAsync()
    return { granted: Boolean(status.granted), canAskAgain: status.canAskAgain !== false }
  } catch {
    return { granted: false, canAskAgain: true }
  }
}

/** 建通知渠道（Android 8+ 必需；重复调用是幂等的） */
async function ensureChannel(): Promise<void> {
  try {
    await Notifications.setNotificationChannelAsync(CHANNEL_ID, {
      name: '任务完成提醒',
      importance: Notifications.AndroidImportance.DEFAULT,
      description: '上传、出图、批量操作完成时提醒',
    })
  } catch {
    // 渠道建不起来就退到默认渠道
  }
}

/**
 * 发一条「任务完成」通知（立即发出，不排期）。
 *
 * @param title 标题（如「出图完成」）
 * @param body 正文（如「3 张候选图可以挑了」）
 * @returns 是否真的发出（关开关/无权限/异常都返回 false，便于测试与日志）
 */
export async function notifyTaskDone(title: string, body: string): Promise<boolean> {
  if (!(await notificationsEnabled())) return false
  if (!(await ensureNotificationPermission())) return false
  try {
    await ensureChannel()
    await Notifications.scheduleNotificationAsync({
      content: { title, body, sound: true },
      // null = 立即发出（不是定时）
      trigger: null,
    })
    return true
  } catch {
    return false
  }
}
