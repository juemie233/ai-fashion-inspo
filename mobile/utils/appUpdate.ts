/** 应用内更新判断（纯逻辑 + 本地节流）。
 *
 * 为什么手机端要自己做：APK 是自建的，没有应用商店推送，用户不主动看仓库就不知道
 * 有新版本。后端 `GET /api/app/release` 只给数据，判断与提示在客户端做：
 * - 只在 `version_code` 更大时提示（同版本重打包不打扰）；
 * - 用户点过「暂不」的版本不再弹（记 version_code，而不是布尔值——下个版本还能提醒）；
 * - 一天最多自动检查一次（检查接口本身很轻，但没必要每次冷启动都发）。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'

/** 用户点「暂不」的版本号 */
const DISMISSED_KEY = 'app:update-dismissed-code'
/** 上次检查时间（毫秒时间戳） */
const LAST_CHECK_KEY = 'app:update-last-check'

/** 自动检查间隔：24 小时 */
export const CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000

/** 是否值得提示（严格大于；同版本/更低版本都算「没有更新」） */
export function isNewerVersion(latestCode: number, currentCode: number): boolean {
  if (!Number.isFinite(latestCode) || !Number.isFinite(currentCode)) return false
  return Math.round(latestCode) > Math.round(currentCode)
}

/** 发布清单对应的安装包是否就绪（兼容旧后端：缺 `apk_available` 字段时按可用处理）
 *
 * 发布清单可能先于 APK 上传：`apk_available === false` 时下载端点会 404，
 * 启动检查（UpdateChecker）与设置页手动检查都先过这一关，避免弹出无法完成的更新提示。
 */
export function isApkAvailable(release: { apk_available?: boolean }): boolean {
  return release.apk_available !== false
}

/** 提示文案（版本号 + 可选更新说明） */
export function buildUpdatePrompt(
  version: string,
  notes?: string | null,
): { title: string; message: string } {
  const title = `发现新版本 v${version}`
  const body = notes?.trim() ? notes.trim() : '包含一批体验与稳定性改进，建议更新后再使用。'
  return { title, message: body }
}

/** 把后端返回的相对下载地址拼成绝对地址（后端部署在局域网，地址随设置页变化） */
export function resolveDownloadUrl(baseUrl: string, downloadUrl: string): string {
  const path = (downloadUrl || '').trim()
  if (!path) return ''
  if (/^https?:\/\//i.test(path)) return path
  const base = (baseUrl || '').trim().replace(/\/+$/, '')
  return `${base}${path.startsWith('/') ? '' : '/'}${path}`
}

/** 读「暂不」的版本号（无记录返回 0） */
export async function loadDismissedCode(): Promise<number> {
  try {
    const raw = await AsyncStorage.getItem(DISMISSED_KEY)
    const value = Number(raw)
    return Number.isFinite(value) && value > 0 ? value : 0
  } catch {
    return 0
  }
}

/** 记住「暂不」的版本号（同样本重复提示不再出现） */
export async function saveDismissedCode(code: number): Promise<void> {
  try {
    if (code > 0) await AsyncStorage.setItem(DISMISSED_KEY, String(Math.round(code)))
  } catch {
    // 记录失败只是多弹一次，不阻塞
  }
}

/** 现在是否该检查（距上次 >= 24h；从未检查过 → 该检查） */
export async function shouldCheckNow(now = Date.now()): Promise<boolean> {
  try {
    const raw = await AsyncStorage.getItem(LAST_CHECK_KEY)
    const last = Number(raw)
    if (!Number.isFinite(last) || last <= 0) return true
    // 设备时间被往回调过也允许检查一次
    const age = now - last
    return age < 0 || age >= CHECK_INTERVAL_MS
  } catch {
    return false
  }
}

/** 记录本次检查时间 */
export async function markChecked(now = Date.now()): Promise<void> {
  try {
    await AsyncStorage.setItem(LAST_CHECK_KEY, String(now))
  } catch {
    // 忽略
  }
}
