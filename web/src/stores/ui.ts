/** UI 状态管理：侧边栏、通知、WebSocket 连接、素材打开模式。 */

import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import {
  applyResolvedTheme,
  getSystemPrefersDark,
  readStoredThemeMode,
  resolveTheme,
  writeStoredThemeMode,
  type ResolvedTheme,
  type ThemeMode,
} from '@/utils/theme'

/** 素材打开方式：new_tab=新标签页打开（默认）/ current_tab=当前页跳转 */
export type MaterialOpenMode = 'new_tab' | 'current_tab'

/** 素材打开模式的 localStorage 键（与项目其它偏好键的 kebab 风格一致） */
const MATERIAL_OPEN_MODE_KEY = 'material-open-mode'

/** 读取持久化的打开模式（非法值回退默认「新标签页打开」） */
function readStoredOpenMode(): MaterialOpenMode {
  const raw = localStorage.getItem(MATERIAL_OPEN_MODE_KEY)
  return raw === 'current_tab' ? 'current_tab' : 'new_tab'
}

export const useUiStore = defineStore('ui', () => {
  /** 侧边栏是否收起 */
  const sidebarCollapsed = ref(false)
  /** WebSocket 连接状态 */
  const wsConnected = ref(false)
  /** 当前正在进行的 AI 分析数量 */
  const analyzingCount = ref(0)
  /** 素材打开模式（全局生效：素材库/搜索/合集/相似推荐等所有素材卡片的点击行为） */
  const materialOpenMode = ref<MaterialOpenMode>(readStoredOpenMode())
  /** 主题模式：浅色/深色/跟随系统 */
  const themeMode = ref<ThemeMode>(readStoredThemeMode())
  /** 当前系统是否偏好深色（仅 system 模式用于解析实际主题） */
  const systemPrefersDark = ref(getSystemPrefersDark())
  /** 实际渲染主题 */
  const resolvedTheme = computed<ResolvedTheme>(() =>
    resolveTheme(themeMode.value, systemPrefersDark.value),
  )

  let systemThemeQuery: MediaQueryList | null = null

  function handleSystemThemeChange(event: MediaQueryListEvent) {
    systemPrefersDark.value = event.matches
  }

  /** 应用启动时调用：绑定系统主题监听并立即写 DOM，避免首屏留浅色。 */
  function initTheme() {
    if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
      systemThemeQuery?.removeEventListener('change', handleSystemThemeChange)
      systemThemeQuery = window.matchMedia('(prefers-color-scheme: dark)')
      systemPrefersDark.value = systemThemeQuery.matches
      systemThemeQuery.addEventListener?.('change', handleSystemThemeChange)
    }
    applyResolvedTheme(resolvedTheme.value)
  }

  function setThemeMode(mode: ThemeMode) {
    themeMode.value = mode
    writeStoredThemeMode(mode)
    applyResolvedTheme(resolvedTheme.value)
  }

  // 偏好持久化：刷新或跨会话保留用户选择
  watch(materialOpenMode, (v) => {
    localStorage.setItem(MATERIAL_OPEN_MODE_KEY, v)
  })

  watch(resolvedTheme, (theme) => applyResolvedTheme(theme), { flush: 'sync' })

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  function setAnalyzingCount(count: number) {
    analyzingCount.value = count
  }

  function setMaterialOpenMode(mode: MaterialOpenMode) {
    materialOpenMode.value = mode
  }

  return {
    sidebarCollapsed,
    wsConnected,
    analyzingCount,
    materialOpenMode,
    themeMode,
    resolvedTheme,
    initTheme,
    setThemeMode,
    toggleSidebar,
    setAnalyzingCount,
    setMaterialOpenMode,
  }
})
