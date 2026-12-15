/** f2 采集纯逻辑（补缺）：脏响应归一与参数拼装的类型兜底。
 *
 * 既有 `f2Collect.test.ts` 覆盖常规归一与错误分类；这里补它没打到的分支：
 * null/非数组响应、脏文件夹项（null / 缺 name / 数字 id / total 非数字）、
 * 非法 total_folders/total_works、以及 buildImportParams 收到非数组/数字 id 的兜底。
 */

import { buildImportParams, normalizeCollects } from '../utils/f2Collect'

describe('normalizeCollects 异常响应兜底', () => {
  it('响应为 null / undefined：给出空清单而不是崩', () => {
    const empty = { folders: [], total_folders: 0, total_works: 0, cookie_source: null }
    expect(normalizeCollects(null)).toEqual(empty)
    expect(normalizeCollects(undefined)).toEqual(empty)
  })

  it('folders 不是数组、统计字段非数字、cookie_source 非字符串：全部安全回退', () => {
    expect(
      normalizeCollects({
        folders: { bad: true },
        total_folders: '未知',
        total_works: '未知',
        cookie_source: 123,
      }),
    ).toEqual({ folders: [], total_folders: 0, total_works: 0, cookie_source: null })
  })

  it('脏文件夹项被丢弃或规整：null/非对象/缺 id 丢掉，数字 id 转字符串，total 非数字按 0', () => {
    const result = normalizeCollects({
      folders: [
        null,
        'not-an-object',
        {},
        { id: 0, name: '数字 id 0', total: '3' },
        { id: 111, total: 'abc' },
        { id: '333', name: '负总数', total: -2 },
      ],
      total_folders: 4,
      total_works: 10,
    })

    expect(result.folders).toEqual([
      { id: '0', name: '数字 id 0', total: 3 },
      { id: '111', name: '', total: 0 },
      { id: '333', name: '负总数', total: -2 },
    ])
    // 后端显式给了统计值就优先用（即使和 folders 条数不一致）
    expect(result.total_folders).toBe(4)
    expect(result.total_works).toBe(10)
  })

  it('total_folders/total_works 缺失或无法解析时按实际清单计算', () => {
    const result = normalizeCollects({
      folders: [
        { id: '1', name: 'A', total: 4 },
        { id: '2', name: 'B', total: 6 },
      ],
      total_works: 'n/a',
    })

    expect(result.total_folders).toBe(2)
    expect(result.total_works).toBe(10)
  })

  it('total_folders/total_works 为 null 时按缺失回退，不因 Number(null)===0 误算成 0', () => {
    const result = normalizeCollects({
      folders: [
        { id: '1', name: 'A', total: null },
        { id: '2', name: 'B', total: '  ' },
        { id: '3', name: 'C', total: '5' },
      ],
      total_folders: null,
      total_works: null,
    })

    // 文件夹 total 为 null / 空白时按缺失记 0
    expect(result.folders.map((folder) => folder.total)).toEqual([0, 0, 5])
    // 统计字段回退为「文件夹数」与「按夹累加」，而不是 0
    expect(result.total_folders).toBe(3)
    expect(result.total_works).toBe(5)
  })

  it('统计字段为空串/空白时按缺失回退；显式给的 0 仍保留', () => {
    const fallback = normalizeCollects({
      folders: [{ id: '1', name: 'A', total: 2 }],
      total_folders: '',
      total_works: '   ',
    })
    expect(fallback.total_folders).toBe(1)
    expect(fallback.total_works).toBe(2)

    const explicitZero = normalizeCollects({
      folders: [{ id: '1', name: 'A', total: 2 }],
      total_folders: 0,
      total_works: 0,
    })
    expect(explicitZero.total_folders).toBe(0)
    expect(explicitZero.total_works).toBe(0)
  })
})

describe('buildImportParams 脏输入兜底', () => {
  it('非数组输入（运行时脏数据）直接拒绝，避免发出空 query 平铺整棵收藏目录', () => {
    expect(() => buildImportParams(null as unknown as string[])).toThrow('请至少选择一个收藏夹')
    expect(() => buildImportParams('111,222' as unknown as string[])).toThrow(
      '请至少选择一个收藏夹',
    )
  })

  it('null / 数字 id 归一为字符串并去空白', () => {
    expect(
      buildImportParams([null, 222, ' 111 ', ''] as unknown as string[]),
    ).toEqual({ mode: 'collection', collect_ids: '222,111', fetch: true })
  })
})
