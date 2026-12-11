/** f2 采集：错误归类 + 清单归一 + 提交参数拼装（纯函数，不碰网络）。 */

import { classifyF2Error, describeF2Error, f2ErrorDetail } from '../utils/f2Errors'
import { buildImportParams, normalizeCollects } from '../utils/f2Collect'

describe('f2 错误归类', () => {
  it('Cookie 失效：引导去电脑重新登录', () => {
    const info = describeF2Error({
      response: { status: 400, data: { detail: '读取收藏夹失败：f2 配置里没有 Cookie' } },
    })
    expect(info.kind).toBe('cookie')
    expect(info.hint).toContain('电脑')
    expect(info.raw).toContain('Cookie')
  })

  it('风控：提示等待重试，不引导改配置', () => {
    const info = describeF2Error({
      response: { status: 400, data: { detail: '接口返回 403，疑似风控' } },
    })
    expect(info.kind).toBe('rate_limit')
    expect(info.hint).toContain('再试')
  })

  it('环境问题（No module named）归到 env，不误导用户去登录', () => {
    const info = describeF2Error(
      new Error("No module named 'app.services.f2.report_f2_id_alignment'"),
    )
    expect(info.kind).toBe('env')
    expect(info.title).toContain('f2 环境')
  })

  it('其它错误保留原文，便于贴给维护者', () => {
    const info = describeF2Error({ response: { data: { detail: '状态码 200 但内容为空' } } })
    expect(info.kind).toBe('other')
    expect(info.raw).toBe('状态码 200 但内容为空')
  })

  it('FastAPI 校验错误（detail 是数组）也能取出可读文本', () => {
    expect(
      f2ErrorDetail({ response: { data: { detail: [{ msg: 'Input should be a valid integer' }] } } }),
    ).toBe('Input should be a valid integer')
  })

  it('空文本归类为 other', () => {
    expect(classifyF2Error('')).toBe('other')
  })
})

describe('normalizeCollects', () => {
  it('缺 total 的夹按 0 处理，total_works 兜底为累加', () => {
    const result = normalizeCollects({
      folders: [{ id: '1', name: 'JK合集', total: 9 }, { id: '2', name: '空夹' }],
    })

    expect(result.folders).toEqual([
      { id: '1', name: 'JK合集', total: 9 },
      { id: '2', name: '空夹', total: 0 },
    ])
    expect(result.total_folders).toBe(2)
    expect(result.total_works).toBe(9)
    expect(result.cookie_source).toBeNull()
  })

  it('没有 id 的脏数据被丢掉（避免提交空 id 触发后端异常）', () => {
    const result = normalizeCollects({ folders: [{ name: '无名' }, { id: '3', name: '有 id' }] })
    expect(result.folders).toHaveLength(1)
    expect(result.folders[0].id).toBe('3')
  })

  it('后端给了 total_works 就优先用它', () => {
    const result = normalizeCollects({
      folders: [{ id: '1', name: 'A', total: 5 }],
      total_works: 999,
      cookie_source: 'C:/f2/f2/conf/app.yaml',
    })
    expect(result.total_works).toBe(999)
    expect(result.cookie_source).toContain('app.yaml')
  })
})

describe('buildImportParams', () => {
  it('collect_ids 必须是逗号串（防 axios 数组序列化）', () => {
    expect(buildImportParams(['111', '222'])).toEqual({
      mode: 'collection',
      collect_ids: '111,222',
      fetch: true,
    })
  })

  it('空数组 / 全是空白时拒绝提交', () => {
    expect(() => buildImportParams([])).toThrow('至少选择一个收藏夹')
    expect(() => buildImportParams([' ', ''])).toThrow('至少选择一个收藏夹')
  })

  it('去空白后拼串', () => {
    expect(buildImportParams([' 111 ', '222 ']).collect_ids).toBe('111,222')
  })
})
