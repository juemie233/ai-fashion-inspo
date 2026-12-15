/** 启动时静默检查更新：有新版本才弹一次（用户点过「暂不」的版本不再打扰）。
 *
 * 为什么挂在根布局而不是设置页：更新提示的价值在于「不用主动点」；设置页的入口只是
 * 手动复核（`设置 → 诊断与缓存 → 检查更新`）。
 *
 * 失败静默：后端没配置发布清单（404）、断网、JSON 损坏都不提示——
 * 更新检查不能干扰主流程。
 */

import { useEffect } from 'react'
import { Alert, Linking } from 'react-native'
import appConfig from '../app.json'
import { fetchAppRelease, getApiBaseUrl, type AppRelease } from '../services/api'
import { useInspirationStore } from '../hooks/useInspirations'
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

/** 当前安装包的 versionCode（`app.json` 与 build.gradle 同源） */
export function currentVersionCode(): number {
  const code = appConfig.expo.android?.versionCode
  return typeof code === 'number' ? code : 0
}

export default function UpdateChecker() {
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)

  useEffect(() => {
    let alive = true

    const check = async () => {
      if (!(await shouldCheckNow())) return
      let fetched: AppRelease | null = null
      try {
        fetched = await fetchAppRelease()
      } catch {
        return
      }
      await markChecked()
      if (!alive || !fetched) return
      const release = fetched

      // 发布清单可能先于 APK 上传；安装包不存在时不要弹无法完成的更新提示。
      if (!isApkAvailable(release)) return

      const current = currentVersionCode()
      if (!isNewerVersion(release.version_code, current)) return
      // 用户上次点过「暂不」的同一版本：不再弹
      if ((await loadDismissedCode()) >= release.version_code) return

      const url = resolveDownloadUrl(apiBaseUrl || getApiBaseUrl(), release.download_url)
      const { title, message } = buildUpdatePrompt(release.version, release.notes)
      Alert.alert(title, message, [
        {
          text: '暂不',
          style: 'cancel',
          onPress: () => void saveDismissedCode(release.version_code),
        },
        {
          text: '去下载',
          onPress: () => {
            // 打开系统浏览器下载 APK（下完由用户点安装，不做静默安装）
            if (!url) return
            void Linking.openURL(url).catch(() =>
              Alert.alert('无法打开下载地址', '请检查后端地址配置后重试'),
            )
          },
        },
      ])
    }

    void check()
    return () => {
      alive = false
    }
  }, [apiBaseUrl])

  return null
}
