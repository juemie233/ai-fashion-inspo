/** Spider_XHS 采集结果 composable：筛选/加载、质量审核与 AI 标签分析门禁。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'
import { useSpiderXhsResults } from '../useSpiderXhsResults'
import type { SpiderXhsResultItem } from '@/types/scraper'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/api/client', () => ({ default: mocks }))

function makeItem(over: Partial<SpiderXhsResultItem> = {}): SpiderXhsResultItem {
  return {
    id: 'i1',
    state: 'pending',
    quality_status: 'pending',
    media_type: 'image',
    caption: '正文',
    author: '小红书博主',
    file_path: 'images/2026-12/a.jpg',
    thumbnail_path: 'thumbnails/2026-12/a.jpg',
    is_favorite: false,
    trash_reason: null,
    source_url: 'https://www.xiaohongshu.com/explore/i1',
    created_at: '2026-12-19 12:00:00',
    ...over,
  }
}

const ITEMS = [
  makeItem({ id: 'pending-1', state: 'pending', quality_status: 'pending' }),
  makeItem({ id: 'approved-1', state: 'approved', quality_status: 'approved' }),
  makeItem({ id: 'trash-1', state: 'trash', quality_status: 'approved', trash_reason: '质量差' }),
  makeItem({ id: 'gone-1', state: 'gone', file_path: null, thumbnail_path: null }),
]

function payload(over: Record<string, unknown> = {}) {
  return {
    data: {
      task: {
        id: 7,
        status: 'success',
        created_at: '2026-12-19 11:00:00',
        updated_at: '2026-12-19 11:05:00',
        error: null,
        mode: 'search',
        notes_found: 2,
        total_media: 4,
        imported: 4,
        failed: 0,
      },
      batch_id: 'spider-xhs-7',
      items: ITEMS,
      total: ITEMS.length,
      page: 1,
      size: 60,
      counts: {
        total: 4,
        live: 2,
        trash: 1,
        gone: 1,
        pending: 1,
        approved: 1,
        rejected: 0,
      },
      authors: [{ name: '小红书博主', count: 4 }],
      has_batch: true,
      ...over,
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue(payload())
  mocks.post.mockResolvedValue({
    data: { task_id: 99, count: 1, message: '已提交任务 #99' },
  })
})

describe('useSpiderXhsResults', () => {
  it('打开任务按 task_id 拉取结果，并保留筛选/作者参数', async () => {
    const r = useSpiderXhsResults()

    await r.open(7)

    expect(mocks.get).toHaveBeenCalledWith('/spider-xhs/tasks/7/results', {
      params: { page: 1, size: 60, state: 'all', author: undefined },
    })
    expect(r.openTaskId.value).toBe(7)
    expect(r.items.value).toHaveLength(4)
    expect(r.counts.value.approved).toBe(1)
    expect(r.counts.value.pending).toBe(1)

    await r.setFilter('approved')
    expect(mocks.get).toHaveBeenLastCalledWith('/spider-xhs/tasks/7/results', {
      params: { page: 1, size: 60, state: 'approved', author: undefined },
    })
  })

  it('提交质量审核只把待审核素材传给后端；未选时整批接口由后端收敛', async () => {
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const r = useSpiderXhsResults()
    await r.open(7)

    await r.submitQualityCheck()
    expect(mocks.post).toHaveBeenLastCalledWith('/spider-xhs/tasks/7/quality-check', null)

    await r.submitQualityCheck(['pending-1'])
    expect(mocks.post).toHaveBeenLastCalledWith('/spider-xhs/tasks/7/quality-check', {
      ids: ['pending-1'],
    })
    expect(success).toHaveBeenCalled()
    success.mockRestore()
  })

  it('未通过质量审查的批次不会调用 AI 标签分析接口', async () => {
    mocks.get.mockResolvedValue(
      payload({
        counts: {
          total: 1,
          live: 1,
          trash: 0,
          gone: 0,
          pending: 1,
          approved: 0,
          rejected: 0,
        },
      }),
    )
    const warn = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    const r = useSpiderXhsResults()
    await r.open(7)

    await r.submitAnalysis()

    expect(mocks.post).not.toHaveBeenCalled()
    expect(warn).toHaveBeenCalledWith('本批没有通过质量审查的素材，请先完成质量审核')
    warn.mockRestore()
  })

  it('提交 AI 标签分析只提交已通过项，待审核/垃圾桶/已删除都不会进入请求', async () => {
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const r = useSpiderXhsResults()
    await r.open(7)
    r.selectedIds.value = new Set(['pending-1', 'approved-1', 'trash-1', 'gone-1'])

    expect(r.selectedApproved.value.map((item) => item.id)).toEqual(['approved-1'])
    expect(r.selectedPending.value.map((item) => item.id)).toEqual(['pending-1'])

    await r.submitAnalysis(r.selectedApproved.value.map((item) => item.id))
    expect(mocks.post).toHaveBeenLastCalledWith('/spider-xhs/tasks/7/analyze', {
      ids: ['approved-1'],
    })
    expect(success).toHaveBeenCalled()
    success.mockRestore()
  })

  it('移入垃圾桶只提交在库项并刷新批次结果', async () => {
    mocks.post.mockResolvedValue({ data: { trashed: 1, skipped: 0 } })
    const r = useSpiderXhsResults()
    await r.open(7)
    r.selectedIds.value = new Set(['pending-1', 'approved-1', 'trash-1', 'gone-1'])

    await r.trashSelected('质量差')

    expect(mocks.post).toHaveBeenCalledWith('/inspirations/batch-trash', {
      ids: ['pending-1', 'approved-1'],
      reason: '质量差',
      source: 'manual',
    })
    expect(mocks.get).toHaveBeenCalledTimes(2)
  })
})
