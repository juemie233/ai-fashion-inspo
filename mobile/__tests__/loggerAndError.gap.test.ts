/** 错误文案提取 + 移动端日志（补缺）：`utils/apiError.ts` 与 `utils/logger.ts` 未覆盖分支。
 *
 * `apiError.ts` 是各页面 catch 里唯一的用户文案来源（优先级：后端 detail > Error.message > 兜底），
 * `logger.ts` 负责 release 包日志过滤与诊断文本，两者的边界分支都没被现有用例直接打到。
 */

import { apiErrorMessage, extractApiDetail } from '../utils/apiError'
import { buildDiagnostics, clearLogs, getRecentLogs, logger } from '../utils/logger'

describe('extractApiDetail / apiErrorMessage', () => {
  it('后端 detail 字符串优先，并去掉首尾空白', () => {
    expect(
      extractApiDetail({ response: { data: { detail: '  批次已丢弃  ' } }, message: 'Request failed' }),
    ).toBe('批次已丢弃')
  })

  it('FastAPI 校验错误（detail 是数组）：只拼 msg 字符串，忽略脏项', () => {
    expect(
      extractApiDetail({
        response: {
          data: {
            detail: [
              { msg: 'Input should be a valid integer' },
              { loc: ['body', 'count'] },
              'not-an-object',
              { msg: 'Field required' },
            ],
          },
        },
      }),
    ).toBe('Input should be a valid integer；Field required')
  })

  it('detail 不是字符串/数组时回退 Error.message；没有 message 的普通对象返回空串', () => {
    expect(extractApiDetail({ response: { data: { detail: 123 } }, message: ' 网络错误 ' })).toBe(
      '网络错误',
    )
    expect(extractApiDetail({ response: { data: { detail: { code: 'x' } } } })).toBe('')
  })

  it('非对象输入（null/字符串/数字）返回空串，不崩', () => {
    expect(extractApiDetail(null)).toBe('')
    expect(extractApiDetail(undefined)).toBe('')
    expect(extractApiDetail('plain text')).toBe('')
    expect(extractApiDetail(500)).toBe('')
  })

  it('apiErrorMessage：优先后端 detail，其次 Error.message，最后兜底', () => {
    expect(
      apiErrorMessage({ response: { data: { detail: ' 档位不存在 ' } }, message: 'Request failed' }),
    ).toBe('档位不存在')
    expect(apiErrorMessage(new Error('Network Error'))).toBe('Network Error')
    expect(apiErrorMessage({})).toBe('操作失败，请稍后重试')
    expect(apiErrorMessage({}, '自定义兜底')).toBe('自定义兜底')
  })
})

describe('logger 边界与 release 级别过滤', () => {
  let debugSpy: jest.SpyInstance
  let infoSpy: jest.SpyInstance
  let warnSpy: jest.SpyInstance
  let errorSpy: jest.SpyInstance

  beforeEach(() => {
    clearLogs()
    debugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {})
    infoSpy = jest.spyOn(console, 'info').mockImplementation(() => {})
    warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {})
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    jest.restoreAllMocks()
  })

  it('字符串 detail 原样保留；null/undefined 不写 detail', () => {
    logger.info('带上下文', '用户点击了重试')
    logger.info('无上下文', null)
    logger.info('也没有', undefined)

    const logs = getRecentLogs()
    expect(logs[0].detail).toBe('用户点击了重试')
    expect(logs[1].detail).toBeUndefined()
    expect(logs[2].detail).toBeUndefined()
    expect(infoSpy).toHaveBeenCalledTimes(3)
  })

  it('错误对象没有 stack 时只记 message；不可序列化对象走 String 兜底（不抛错）', () => {
    const noStack = new Error('无栈错误')
    noStack.stack = undefined
    logger.error('失败', noStack)

    const circular: Record<string, unknown> = { name: '环' }
    circular.self = circular
    logger.warn('循环引用', circular)

    const logs = getRecentLogs()
    expect(logs[0].detail).toBe('无栈错误')
    expect(logs[1].detail).toBe('[object Object]')
    expect(errorSpy).toHaveBeenCalledWith(expect.stringContaining('[ERROR]'), '失败 无栈错误')
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('[WARN]'), '循环引用 [object Object]')
  })

  it('debug 级别也写缓冲并走 console.debug', () => {
    logger.debug('调试细节', { step: 1 })

    expect(debugSpy).toHaveBeenCalledWith(expect.stringContaining('[DEBUG]'), '调试细节 {"step":1}')
    expect(getRecentLogs()[0]).toMatchObject({
      level: 'debug',
      message: '调试细节',
      detail: '{"step":1}',
    })
  })

  it('getRecentLogs(limit) 只取最近 N 条；诊断文本带上 detail', () => {
    logger.info('第一条')
    logger.warn('第二条', '附加上下文')
    logger.error('第三条')

    expect(getRecentLogs(2).map((e) => e.message)).toEqual(['第二条', '第三条'])
    const text = buildDiagnostics()
    expect(text).toContain('第二条')
    expect(text).toContain('附加上下文')
    // 诊断文本给的是全部缓冲（方便贴给维护者），不受 getRecentLogs(limit) 影响
    expect(text).toContain('第一条')
  })

  it('release 包（__DEV__=false）只保留 warn/error，debug/info 被过滤', () => {
    const originalDev = (globalThis as { __DEV__?: boolean }).__DEV__
    ;(globalThis as { __DEV__?: boolean }).__DEV__ = false
    try {
      let releaseLogger: typeof import('../utils/logger') | null = null
      jest.isolateModules(() => {
        // eslint-disable-next-line @typescript-eslint/no-var-requires
        releaseLogger = require('../utils/logger') as typeof import('../utils/logger')
      })

      releaseLogger!.logger.debug('调试日志')
      releaseLogger!.logger.info('信息日志')
      releaseLogger!.logger.warn('告警日志')
      releaseLogger!.logger.error('错误日志')

      expect(releaseLogger!.getRecentLogs().map((e) => e.message)).toEqual([
        '告警日志',
        '错误日志',
      ])
      expect(debugSpy).not.toHaveBeenCalled()
      expect(infoSpy).not.toHaveBeenCalled()
      expect(warnSpy).toHaveBeenCalledTimes(1)
      expect(errorSpy).toHaveBeenCalledTimes(1)
    } finally {
      ;(globalThis as { __DEV__?: boolean }).__DEV__ = originalDev
    }
  })
})
