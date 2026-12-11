/** 应用内更新纯逻辑：版本比较、文案、地址拼接、提示节流。 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import {
  buildUpdatePrompt,
  CHECK_INTERVAL_MS,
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

describe('isNewerVersion', () => {
  it('只有更大的 version_code 才算有更新', () => {
    expect(isNewerVersion(35, 34)).toBe(true)
    expect(isNewerVersion(34, 34)).toBe(false)
    expect(isNewerVersion(33, 34)).toBe(false)
  })

  it('非法值一律不提示（避免 NaN 造成永远「有更新」）', () => {
    expect(isNewerVersion(Number.NaN, 34)).toBe(false)
    expect(isNewerVersion(35, Number.NaN)).toBe(false)
  })
})

describe('buildUpdatePrompt', () => {
  it('标题带版本号；有说明用说明，没有给默认文案', () => {
    expect(buildUpdatePrompt('0.10.0', '修复若干问题')).toEqual({
      title: '发现新版本 v0.10.0',
      message: '修复若干问题',
    })
    expect(buildUpdatePrompt('0.10.0', '   ').message).toContain('建议更新')
    expect(buildUpdatePrompt('0.10.0', null).message).toContain('建议更新')
  })
})

describe('resolveDownloadUrl', () => {
  it('相对路径拼到后端地址上', () => {
    expect(resolveDownloadUrl('http://192.168.1.3:18888', '/api/app/download?version=0.10.0')).toBe(
      'http://192.168.1.3:18888/api/app/download?version=0.10.0',
    )
    // 地址末尾带斜杠也不重复
    expect(resolveDownloadUrl('http://h:1/', '/api/x')).toBe('http://h:1/api/x')
  })

  it('绝对地址原样返回（允许后端给外部地址）', () => {
    expect(resolveDownloadUrl('http://h:1', 'https://example.com/a.apk')).toBe(
      'https://example.com/a.apk',
    )
  })

  it('空地址返回空串（调用方据此不打开浏览器）', () => {
    expect(resolveDownloadUrl('http://h:1', '')).toBe('')
  })
})

describe('检查节流与「暂不」记忆', () => {
  it('从未检查过 → 该检查；检查后 24h 内不再检查', async () => {
    const now = new Date('2026-12-11T10:00:00Z').getTime()
    expect(await shouldCheckNow(now)).toBe(true)

    await markChecked(now)
    expect(await shouldCheckNow(now + 1000)).toBe(false)
    expect(await shouldCheckNow(now + CHECK_INTERVAL_MS - 1000)).toBe(false)
    expect(await shouldCheckNow(now + CHECK_INTERVAL_MS + 1000)).toBe(true)
  })

  it('设备时间被往回调过也允许再检查一次', async () => {
    const now = new Date('2026-12-11T10:00:00Z').getTime()
    await markChecked(now)
    expect(await shouldCheckNow(now - 60_000)).toBe(true)
  })

  it('「暂不」记的是版本号：同版本记住，更高版本仍会提示', async () => {
    expect(await loadDismissedCode()).toBe(0)

    await saveDismissedCode(35)
    expect(await loadDismissedCode()).toBe(35)
    // 调用方判断 dismissed >= latest，因此 36 仍会弹
    expect((await loadDismissedCode()) >= 36).toBe(false)

    await saveDismissedCode(0) // 0 不写入，保留原记录
    expect(await loadDismissedCode()).toBe(35)
  })
})
