/** G 项：小红书采集纯函数 —— 参数构造/校验 + 错误四分类。 */

import {
  buildXhsFetchPayload,
  classifyXhsError,
  XHS_LIMIT_DEFAULT,
  XHS_LIMIT_MAX,
  XHS_LIMIT_MIN,
  XHS_MODE_OPTIONS,
} from '../utils/xhsCollect'

describe('buildXhsFetchPayload（参数构造与校验）', () => {
  it('关键词搜索：query 去首尾空格，空条数用默认 20', () => {
    expect(buildXhsFetchPayload('search', '  通勤穿搭  ', '')).toEqual({
      mode: 'search',
      query: '通勤穿搭',
      limit: XHS_LIMIT_DEFAULT,
    })
  })

  it('链接类模式：url 去首尾空格，条数按输入', () => {
    expect(
      buildXhsFetchPayload('note', ' https://www.xiaohongshu.com/explore/abc ', '30'),
    ).toEqual({
      mode: 'note',
      url: 'https://www.xiaohongshu.com/explore/abc',
      limit: 30,
    })
    expect(buildXhsFetchPayload('user', 'https://www.xiaohongshu.com/user/profile/1', '5')).toEqual(
      { mode: 'user', url: 'https://www.xiaohongshu.com/user/profile/1', limit: 5 },
    )
  })

  it('空输入：按模式给不同的中文提示', () => {
    expect(() => buildXhsFetchPayload('search', '   ', '20')).toThrow('请先填写搜索关键词')
    expect(() => buildXhsFetchPayload('note', '', '20')).toThrow(
      '请先填写笔记链接或博主主页链接',
    )
  })

  it('条数越界/非整数：提示 1~200', () => {
    const msg = `采集条数需在 ${XHS_LIMIT_MIN}~${XHS_LIMIT_MAX} 之间`
    expect(() => buildXhsFetchPayload('search', 'a', '0')).toThrow(msg)
    expect(() => buildXhsFetchPayload('search', 'a', '201')).toThrow(msg)
    expect(() => buildXhsFetchPayload('search', 'a', 'abc')).toThrow(msg)
    expect(() => buildXhsFetchPayload('search', 'a', '2.5')).toThrow(msg)
  })

  it('模式表：5 种模式（不含 comments），且 search 是唯一需要 query 的', () => {
    expect(XHS_MODE_OPTIONS.map((m) => m.key)).toEqual([
      'search',
      'note',
      'user',
      'likes',
      'collects',
    ])
    expect(XHS_MODE_OPTIONS.filter((m) => m.needsQuery).map((m) => m.key)).toEqual(['search'])
  })
})

describe('classifyXhsError（Cookie / 风控 / 环境 / 其它）', () => {
  it('Cookie 失效/未配置', () => {
    expect(classifyXhsError('未找到小红书 Cookie：storage/cookies/xhs.txt').kind).toBe('cookie')
    expect(classifyXhsError('登录态已失效，请重新登录').kind).toBe('cookie')
  })

  it('风控 / 验证码', () => {
    expect(classifyXhsError('触发风控，需要验证码').kind).toBe('risk')
    expect(classifyXhsError('请求频繁，请稍后再试').kind).toBe('risk')
  })

  it('环境未就绪', () => {
    expect(classifyXhsError('未找到 Spider_XHS 外部仓库目录：/opt/spider_xhs').kind).toBe('env')
    expect(classifyXhsError('缺少桥接脚本：backend/scripts/spider_xhs_bridge.py').kind).toBe('env')
  })

  it('其它：给通用标题与提示', () => {
    const info = classifyXhsError('unknown boom')
    expect(info.kind).toBe('other')
    expect(info.title).toBe('采集提交失败')
  })
})
