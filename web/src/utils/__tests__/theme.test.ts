/** 主题工具：偏好读取、系统解析、DOM 属性写入。 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  applyResolvedTheme,
  getSystemPrefersDark,
  readStoredThemeMode,
  resolveTheme,
  THEME_STORAGE_KEY,
  writeStoredThemeMode,
} from '../theme'

describe('theme 工具', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.style.colorScheme = ''
    document.body.removeAttribute('arco-theme')
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('默认跟随系统，读取合法值并忽略非法值', () => {
    expect(readStoredThemeMode()).toBe('system')
    localStorage.setItem(THEME_STORAGE_KEY, 'dark')
    expect(readStoredThemeMode()).toBe('dark')
    localStorage.setItem(THEME_STORAGE_KEY, 'not-a-theme')
    expect(readStoredThemeMode()).toBe('system')
  })

  it('写入偏好并解析实际主题', () => {
    writeStoredThemeMode('light')
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light')
    expect(resolveTheme('light', true)).toBe('light')
    expect(resolveTheme('dark', false)).toBe('dark')
    expect(resolveTheme('system', true)).toBe('dark')
    expect(resolveTheme('system', false)).toBe('light')
  })

  it('应用深色/浅色主题到 html 与 body', () => {
    applyResolvedTheme('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(document.documentElement.style.colorScheme).toBe('dark')
    expect(document.body.getAttribute('arco-theme')).toBe('dark')

    applyResolvedTheme('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(document.body.hasAttribute('arco-theme')).toBe(false)
  })

  it('读取系统深色偏好', () => {
    const matchMedia = vi.fn(() => ({ matches: true }))
    vi.stubGlobal('matchMedia', matchMedia)
    expect(getSystemPrefersDark()).toBe(true)
    expect(matchMedia).toHaveBeenCalledWith('(prefers-color-scheme: dark)')
  })
})
