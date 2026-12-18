/** 响应式断点常量：四档标准值与 AppLayout 查询串保持一致。 */

import { describe, expect, it } from 'vitest'
import { RESPONSIVE_BREAKPOINTS, SHELL_COMPACT_MEDIA_QUERY } from '../breakpoints'

describe('responsive breakpoints', () => {
  it('四档断点与侧栏查询串固定', () => {
    expect(RESPONSIVE_BREAKPOINTS).toEqual({
      shell: 1024,
      content: 900,
      mobile: 767,
      narrow: 600,
    })
    expect(SHELL_COMPACT_MEDIA_QUERY).toBe('(max-width: 1024px)')
  })
})
