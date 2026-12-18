/** 响应式断点单一来源（与 CSS 媒体查询保持同值）。
 *
 * - 1024：平板/窄桌面，侧栏收为 64px 图标栏；
 * - 900：内容区两栏转单栏 / 筛选面板堆叠；
 * - 767：手机布局；
 * - 600：窄屏页眉与边距微调。
 *
 * CSS 媒体查询无法直接引用 TS 常量，样式文件统一使用这四档字面量。
 */

export const RESPONSIVE_BREAKPOINTS = {
  shell: 1024,
  content: 900,
  mobile: 767,
  narrow: 600,
} as const

/** 与 AppLayout 样式中的 @media (max-width: 1024px) 保持一致 */
export const SHELL_COMPACT_MEDIA_QUERY = `(max-width: ${RESPONSIVE_BREAKPOINTS.shell}px)`
