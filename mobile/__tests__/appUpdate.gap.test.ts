/** 应用内更新纯逻辑（补缺）：AsyncStorage 异常兜底、相对地址拼接边界。
 *
 * 既有 `appUpdate.test.ts` 覆盖版本比较、文案、节流与「暂不」记忆；
 * 这里补它没打到的异常分支：存储读写失败时「宁可跳过检查也不刷屏」/「读不到记录按未暂不处理」。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import {
  buildUpdatePrompt,
  isApkAvailable,
  isNewerVersion,
  loadDismissedCode,
  markChecked,
  resolveDownloadUrl,
  saveDismissedCode,
  shouldCheckNow,
} from '../utils/appUpdate'

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
})

describe('resolveDownloadUrl 边界', () => {
  it('相对地址没有前导斜杠时补一个；后端地址为空时只返回路径', () => {
    expect(resolveDownloadUrl('http://h:1/', 'api/x')).toBe('http://h:1/api/x')
    expect(resolveDownloadUrl('', '/api/x')).toBe('/api/x')
    expect(resolveDownloadUrl('  http://h:1///  ', '/api/x')).toBe('http://h:1/api/x')
  })
})

describe('存储异常兜底', () => {
  it('读「暂不」记录失败 → 当作没暂不（0），下次仍会提醒', async () => {
    ;(AsyncStorage.getItem as jest.Mock).mockRejectedValueOnce(new Error('storage down'))

    await expect(loadDismissedCode()).resolves.toBe(0)
  })

  it('读「上次检查时间」失败 → 返回 false（宁可这次不查，也不每次冷启动都弹检查）', async () => {
    ;(AsyncStorage.getItem as jest.Mock).mockRejectedValueOnce(new Error('storage down'))

    await expect(shouldCheckNow()).resolves.toBe(false)
  })

  it('写「暂不」与「检查时间」失败都被吞掉，不影响主流程', async () => {
    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))

    await expect(saveDismissedCode(36)).resolves.toBeUndefined()

    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))
    await expect(markChecked(123456)).resolves.toBeUndefined()
  })
})

describe('文案与版本比较补充', () => {
  it('更新说明会 trim 后展示；只有空白仍走默认文案', () => {
    expect(buildUpdatePrompt('0.11.0', '  修复若干问题  ').message).toBe('修复若干问题')
    expect(buildUpdatePrompt('0.11.0', '').message).toContain('建议更新')
  })

  it('version_code 带小数时四舍五入后再比较（避免后端脏数据误报更新）', () => {
    expect(isNewerVersion(35.6, 35)).toBe(true)
    expect(isNewerVersion(35.4, 35)).toBe(false)
  })
})

describe('isApkAvailable（安装包就绪判断）', () => {
  it('apk_available=false 视为未就绪；true 或旧后端缺字段视为就绪', () => {
    expect(isApkAvailable({ apk_available: false })).toBe(false)
    expect(isApkAvailable({ apk_available: true })).toBe(true)
    expect(isApkAvailable({})).toBe(true)
  })
})
