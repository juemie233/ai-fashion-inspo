/**
 * 素材详情页（`DetailView`）的色情标记交互：12-11 新增。
 *
 * 约定：详情页展示原图 + 明确提示，不做模糊；用户可在工具栏「标记为色情图片 /
 * 取消色情标记」（直链/搜索进入也要能补标记）。行为风险点：
 * - 标记/取消必须走 PATCH 并同步本地详情、素材库 store 缓存（返回列表不显示旧状态）；
 * - 保存中防重复点击（避免重复 PATCH）；
 * - 失败时不能改本地状态（否则界面与后端不一致），并给出后端原因；
 * - 已删除（垃圾桶）素材不显示标记入口。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArcoVue, { Message } from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  fetchInspiration: vi.fn(),
  toggleFavorite: vi.fn(),
  updateRating: vi.fn(),
  moveToTrash: vi.fn(),
  restoreInspiration: vi.fn(),
  deleteInspiration: vi.fn(),
  removeTagFromInspiration: vi.fn(),
  analyzeInspiration: vi.fn(),
  fetchSimilar: vi.fn(),
  updatePornographic: vi.fn(),
  taskGet: vi.fn(),
  routerPush: vi.fn(),
  routerReplace: vi.fn(),
  routeQuery: {} as Record<string, string>,
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { id: 'insp-1' }, query: mocks.routeQuery }),
  useRouter: () => ({ push: mocks.routerPush, replace: mocks.routerReplace }),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.taskGet, post: vi.fn(), delete: vi.fn(), patch: vi.fn() },
}))

function mockApiClientDefaults() {
  mocks.taskGet.mockImplementation((url: string) => {
    if (url.startsWith('/tasks/')) {
      return Promise.resolve({
        data: { id: Number(url.split('/').pop()), status: 'success', result: null },
      })
    }
    if (url.startsWith('/inspirations')) {
      return Promise.resolve({ data: { items: [], total: 0, page: 1, size: 50 } })
    }
    if (url.startsWith('/search/similar')) {
      return Promise.resolve({ data: { similar: [] } })
    }
    return Promise.resolve({ data: {} })
  })
}

vi.mock('@/api/inspirations', async () => {
  const actual = await vi.importActual<typeof import('@/api/inspirations')>('@/api/inspirations')
  return {
    ...actual,
    fetchInspiration: mocks.fetchInspiration,
    toggleFavorite: mocks.toggleFavorite,
    updateRating: mocks.updateRating,
    moveToTrash: mocks.moveToTrash,
    restoreInspiration: mocks.restoreInspiration,
    deleteInspiration: mocks.deleteInspiration,
    removeTagFromInspiration: mocks.removeTagFromInspiration,
    analyzeInspiration: mocks.analyzeInspiration,
    updatePornographic: mocks.updatePornographic,
    getFileUrl: (p: string) => `/files/${p}`,
    fetchSimilarInspirations: mocks.fetchSimilar,
  }
})

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
  modelsApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
  addInspirationBlogger: vi.fn(),
  addInspirationModel: vi.fn(),
  removeInspirationBlogger: vi.fn(),
  removeInspirationModel: vi.fn(),
}))

vi.mock('@/api/collections', () => ({
  fetchCollections: vi.fn().mockResolvedValue([]),
  addInspirationsToCollection: vi.fn(),
  evaluateSmartCollection: vi.fn(),
  createCollection: vi.fn(),
}))

vi.mock('@/api/tags', () => ({
  fetchTags: vi.fn().mockResolvedValue([]),
  recordTagCorrection: vi.fn(),
  fetchTagSuggestions: vi.fn().mockResolvedValue([]),
}))

import DetailView from '../DetailView.vue'
import { useInspirationsStore } from '@/stores/inspirations'

const DETAIL = {
  id: 'insp-1',
  file_path: 'images/2026-10/a.jpg',
  thumbnail_path: 'thumbnails/a.jpg',
  media_type: 'image',
  source_type: 'douyin',
  quality_status: 'approved',
  is_favorite: false,
  is_pornographic: false,
  rating: 0,
  deleted_at: null,
  trash_reason: null,
  tags: [],
  bloggers: [],
  models: [],
  created_at: '2026-10-20T10:00:00',
  updated_at: '2026-10-20T10:00:00',
}

const mounted: Array<ReturnType<typeof mount>> = []

function mountView() {
  const wrapper = mount(DetailView, {
    global: {
      plugins: [ArcoVue],
      stubs: {
        DetailMediaPane: true,
        DetailInfoPanel: true,
        SimilarSection: true,
        CollectionPickerModal: true,
        ImageCropModal: true,
        TagCorrectionModal: true,
        DetailTrashModal: true,
      },
    },
  })
  mounted.push(wrapper)
  return wrapper
}

function findButton(wrapper: VueWrapper, text: string) {
  return wrapper.findAll('button').find((b) => b.text().includes(text))
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('DetailView 色情标记', () => {
  let successSpy: ReturnType<typeof vi.spyOn>
  let errorSpy: ReturnType<typeof vi.spyOn>

  afterEach(() => {
    // 详情页挂载了键盘翻页监听：用例结束统一卸载，避免残留监听影响其他用例
    while (mounted.length) mounted.pop()!.unmount()
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.routeQuery = {}
    mocks.fetchInspiration.mockResolvedValue(structuredClone(DETAIL))
    mocks.toggleFavorite.mockImplementation(async (_id: string, fav: boolean) => ({
      is_favorite: fav,
      favorited_at: fav ? '2026-11-19T08:00:00Z' : null,
    }))
    mocks.updateRating.mockResolvedValue({})
    mocks.moveToTrash.mockResolvedValue({})
    mocks.restoreInspiration.mockResolvedValue({ deleted_at: null, trash_reason: null })
    mocks.deleteInspiration.mockResolvedValue({})
    mocks.removeTagFromInspiration.mockResolvedValue({})
    mocks.fetchSimilar.mockResolvedValue({ items: [] })
    mocks.analyzeInspiration.mockResolvedValue({
      task_id: null,
      inspiration_id: 'insp-1',
      message: '该素材已在分析队列中',
      status: 'analyzing',
      ollama_will_start: false,
    })
    mockApiClientDefaults()
    successSpy = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    errorSpy = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
  })

  it('未标记素材：显示「标记为色情图片」，点击后 PATCH true 并同步详情与 store', async () => {
    mocks.updatePornographic.mockResolvedValue({ id: 'insp-1', is_pornographic: true })
    const store = useInspirationsStore()
    store.items = [{ id: 'insp-1', is_pornographic: false } as never]

    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).not.toContain('此素材已标记为色情图片')

    const markBtn = findButton(wrapper, '标记为色情图片')
    expect(markBtn).toBeTruthy()
    await markBtn!.trigger('click')
    await flushPromises()

    expect(mocks.updatePornographic).toHaveBeenCalledWith('insp-1', true)
    // 详情立即切到已标记态：按钮与提示同步
    expect(findButton(wrapper, '取消色情标记')).toBeTruthy()
    expect(wrapper.text()).toContain('此素材已标记为色情图片')
    expect(successSpy).toHaveBeenCalledWith('已标记为色情图片，素材库将模糊显示')
    // 列表缓存与当前详情同步，返回素材库不显示旧状态
    expect(store.items[0].is_pornographic).toBe(true)
  })

  it('已标记素材：进入即显示提示与「取消色情标记」，点击后 PATCH false 并恢复', async () => {
    mocks.fetchInspiration.mockResolvedValue(structuredClone({ ...DETAIL, is_pornographic: true }))
    mocks.updatePornographic.mockResolvedValue({ id: 'insp-1', is_pornographic: false })
    const store = useInspirationsStore()
    store.items = [{ id: 'insp-1', is_pornographic: true } as never]

    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('此素材已标记为色情图片')

    const unmarkBtn = findButton(wrapper, '取消色情标记')
    expect(unmarkBtn).toBeTruthy()
    await unmarkBtn!.trigger('click')
    await flushPromises()

    expect(mocks.updatePornographic).toHaveBeenCalledWith('insp-1', false)
    expect(findButton(wrapper, '标记为色情图片')).toBeTruthy()
    expect(wrapper.text()).not.toContain('此素材已标记为色情图片')
    expect(successSpy).toHaveBeenCalledWith('已取消色情图片标记')
    expect(store.items[0].is_pornographic).toBe(false)
  })

  it('保存中防重复点击：只发一次 PATCH，完成后才更新界面', async () => {
    const pending = deferred<{ id: string; is_pornographic: boolean }>()
    mocks.updatePornographic.mockReturnValueOnce(pending.promise)
    const wrapper = mountView()
    await flushPromises()

    const markBtn = findButton(wrapper, '标记为色情图片')!
    await markBtn.trigger('click')
    await markBtn.trigger('click')
    expect(mocks.updatePornographic).toHaveBeenCalledTimes(1)

    pending.resolve({ id: 'insp-1', is_pornographic: true })
    await flushPromises()
    expect(findButton(wrapper, '取消色情标记')).toBeTruthy()
    expect(mocks.updatePornographic).toHaveBeenCalledTimes(1)
  })

  it('保存失败：透出后端文案、不改本地标记、恢复可重试', async () => {
    mocks.updatePornographic.mockRejectedValueOnce({
      response: { data: { detail: '素材已被删除' } },
    })
    const wrapper = mountView()
    await flushPromises()

    await findButton(wrapper, '标记为色情图片')!.trigger('click')
    await flushPromises()

    expect(errorSpy).toHaveBeenCalledWith('素材已被删除')
    // 失败不能偷偷改成「已标记」
    expect(findButton(wrapper, '标记为色情图片')).toBeTruthy()
    expect(wrapper.text()).not.toContain('此素材已标记为色情图片')

    // 可重试：第二次成功
    mocks.updatePornographic.mockResolvedValueOnce({ id: 'insp-1', is_pornographic: true })
    await findButton(wrapper, '标记为色情图片')!.trigger('click')
    await flushPromises()
    expect(findButton(wrapper, '取消色情标记')).toBeTruthy()
  })

  it('保存失败且无后端文案：回退「更新色情图片标记失败」', async () => {
    mocks.updatePornographic.mockRejectedValueOnce(null)
    const wrapper = mountView()
    await flushPromises()

    await findButton(wrapper, '标记为色情图片')!.trigger('click')
    await flushPromises()

    expect(errorSpy).toHaveBeenCalledWith('更新色情图片标记失败')
  })

  it('已删除（垃圾桶）素材不显示色情标记入口', async () => {
    mocks.fetchInspiration.mockResolvedValue(
      structuredClone({ ...DETAIL, deleted_at: '2026-12-01T00:00:00Z', trash_reason: '其他' }),
    )
    const wrapper = mountView()
    await flushPromises()

    expect(findButton(wrapper, '标记为色情图片')).toBeUndefined()
    expect(findButton(wrapper, '取消色情标记')).toBeUndefined()
  })
})
