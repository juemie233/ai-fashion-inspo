/** f2 采集的纯逻辑：清单归一 + 提交参数拼装（便于单测，避开 axios 闭包）。
 *
 * ⚠ 为什么参数拼装要单独一个函数：`submitF2CollectionImport` 直接调 `apiClient.post`，
 * 在 jest 里 mock `apiClient` 拦不住（api.ts 内部闭包引用的是模块自己的实例），
 * 所以把「拼 query」抽出来测——这恰恰是最容易出错的地方（历史上数组被序列化成
 * `collect_ids[]=a&...`，后端收到空、整棵收藏目录被平铺收进库）。
 */

/** 收藏夹（归一后的结构，与 services/api 的 F2CollectFolder 对齐） */
export interface F2CollectFolderLike {
  id: string
  name: string
  total: number
}

export interface F2CollectsLike {
  folders: F2CollectFolderLike[]
  total_folders: number
  total_works: number
  cookie_source: string | null
}

/** 数值字段归一：null / 空串 / 非数字 / 布尔都按「缺失」返回 null，交给调用方回退
 *
 * 不能直接用 `Number.isFinite(Number(raw.x))`：`Number(null)` 与 `Number('')` 都是 0，
 * 会把「后端没给」误当成「后端明确给了 0」。
 */
function toFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

/** 把后端 `/scraper/f2-collects` 的响应归一：缺字段兜底、total 缺失时按夹数累加 */
export function normalizeCollects(data: unknown): F2CollectsLike {
  const raw = (data ?? {}) as {
    folders?: unknown
    total_folders?: unknown
    total_works?: unknown
    cookie_source?: unknown
  }
  const folders: F2CollectFolderLike[] = (Array.isArray(raw.folders) ? raw.folders : [])
    .map((item) => {
      const folder = (item ?? {}) as { id?: unknown; name?: unknown; total?: unknown }
      return {
        id: String(folder.id ?? ''),
        name: String(folder.name ?? ''),
        total: toFiniteNumber(folder.total) ?? 0,
      }
    })
    .filter((folder) => folder.id !== '')

  const summed = folders.reduce((sum, folder) => sum + folder.total, 0)
  return {
    folders,
    total_folders: toFiniteNumber(raw.total_folders) ?? folders.length,
    total_works: toFiniteNumber(raw.total_works) ?? summed,
    cookie_source: typeof raw.cookie_source === 'string' ? raw.cookie_source : null,
  }
}

/** 提交「按收藏夹下载」的 query 参数（collect_ids 用逗号串，见上方注释） */
export function buildImportParams(collectIds: string[]): {
  mode: 'collection'
  collect_ids: string
  fetch: boolean
} {
  const ids = (Array.isArray(collectIds) ? collectIds : []).map((id) => String(id ?? '').trim())
  const valid = ids.filter((id) => id !== '')
  if (valid.length === 0) throw new Error('请至少选择一个收藏夹')
  return { mode: 'collection', collect_ids: valid.join(','), fetch: true }
}
