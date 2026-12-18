/** 主题模式与 DOM 应用（浅色 / 深色 / 跟随系统）。
 *
 * 唯一真源：localStorage 的 ``theme-mode``；Arco 深色主题通过 body 上的
 * ``arco-theme="dark"`` 生效，同时把解析后的主题写到 html[data-theme]，
 * 供全局 CSS 令牌和首屏内联脚本使用。
 */

export type ThemeMode = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'theme-mode'

const VALID_MODES: readonly ThemeMode[] = ['light', 'dark', 'system']

/** 读取持久化主题：非法/不可用值回退「跟随系统」。 */
export function readStoredThemeMode(): ThemeMode {
  if (typeof localStorage === 'undefined') return 'system'
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY)
    return raw && (VALID_MODES as readonly string[]).includes(raw) ? (raw as ThemeMode) : 'system'
  } catch {
    return 'system'
  }
}

/** 写入主题偏好（localStorage 不可用时静默忽略）。 */
export function writeStoredThemeMode(mode: ThemeMode): void {
  if (typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(THEME_STORAGE_KEY, mode)
  } catch {
    // 隐私模式/存储已满时不影响当前会话切换
  }
}

/** 当前系统是否偏好深色。 */
export function getSystemPrefersDark(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
  )
}

/** 把用户模式解析成实际渲染主题。 */
export function resolveTheme(mode: ThemeMode, prefersDark: boolean): ResolvedTheme {
  if (mode === 'system') return prefersDark ? 'dark' : 'light'
  return mode
}

/** 把主题写到 DOM：html[data-theme] + body[arco-theme] + color-scheme。 */
export function applyResolvedTheme(theme: ResolvedTheme): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.dataset.theme = theme
  root.style.colorScheme = theme
  const body = document.body
  if (!body) return
  if (theme === 'dark') body.setAttribute('arco-theme', 'dark')
  else body.removeAttribute('arco-theme')
}
