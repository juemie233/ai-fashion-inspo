/** API 错误文案（P1-3）：后端 detail + X-Request-ID 拼接。 */

import { describe, expect, it } from 'vitest'
import { getApiErrorMessage } from '../apiError'

describe('getApiErrorMessage', () => {
  it('优先后端 detail，并在有 request_id 时附上', () => {
    const error = {
      response: {
        data: { detail: '任务不存在' },
        headers: { 'x-request-id': 'req-123456' },
      },
    }
    expect(getApiErrorMessage(error)).toBe('任务不存在（请求ID: req-123456）')
  })

  it('无响应头时保持原文案', () => {
    const error = { response: { data: { detail: '操作失败' }, headers: {} } }
    expect(getApiErrorMessage(error, '兜底')).toBe('操作失败')
  })

  it('非对象错误回退兜底文案', () => {
    expect(getApiErrorMessage(null, '兜底')).toBe('兜底')
  })

  it('axios 超时转成中文提示（不把英文 timeout 直接裸露给用户）', () => {
    const timeout = {
      code: 'ECONNABORTED',
      message: 'timeout of 120000ms exceeded',
      response: { headers: { 'x-request-id': 'req-timeout' } },
    }
    expect(getApiErrorMessage(timeout)).toBe(
      '请求超时：后端可能仍在处理，请稍后重试（请求ID: req-timeout）',
    )
  })

  it('422 校验错误 detail 为数组时收敛成可读中文（含字段路径）', () => {
    const error = {
      response: {
        data: {
          detail: [
            {
              loc: ['body', 'inspiration_ids'],
              msg: 'List should have at most 30000 items after validation, not 50000',
              type: 'too_long',
            },
            { loc: ['query', 'limit'], msg: 'Input should be less than or equal to 5000' },
          ],
        },
        headers: {},
      },
    }
    const message = getApiErrorMessage(error, '兜底')
    expect(message).toContain('请求参数校验失败')
    expect(message).toContain('inspiration_ids')
    expect(message).toContain('at most 30000')
    expect(message).toContain('limit')
  })

  it('422 数组为空 / 无法解析项时仍给出中文兜底', () => {
    const empty = { response: { data: { detail: [] }, headers: {} } }
    expect(getApiErrorMessage(empty)).toBe('请求参数校验失败')

    const unknown = { response: { data: { detail: [{ foo: 'bar' }] }, headers: {} } }
    expect(getApiErrorMessage(unknown)).toBe('请求参数校验失败')
  })

  it('对象型 detail（error + hint）展开为中文提示，不丢失 hint', () => {
    const error = {
      response: {
        data: {
          detail: {
            error: 'xiaohongshu Cookie 已失效: 服务端判定未登录（success=false）',
            hint: '请在「源配置」页重新导入 Cookie，或点击「校验」确认登录态后再创建任务',
            command: 'chrome --remote-debugging-port=9222',
          },
        },
        headers: { 'x-request-id': 'req-obj' },
      },
    }
    expect(getApiErrorMessage(error, '创建失败')).toBe(
      'xiaohongshu Cookie 已失效: 服务端判定未登录（success=false）；' +
        '请在「源配置」页重新导入 Cookie，或点击「校验」确认登录态后再创建任务（请求ID: req-obj）',
    )
  })

  it('对象型 detail 只有 message/msg 时也能提取，不出现 [object Object]', () => {
    const error = {
      response: { data: { detail: { message: '后端繁忙', msg: '请稍后重试' } }, headers: {} },
    }
    expect(getApiErrorMessage(error, '兜底')).toBe('后端繁忙；请稍后重试')
  })
})
