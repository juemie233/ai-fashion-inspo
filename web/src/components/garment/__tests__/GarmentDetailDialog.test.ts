/**
 * 单品详情弹窗（GarmentDetailDialog）测试：
 * - 打开同步表单，改名称后保存调用 updateGarment 并 emit updated；
 * - 未保存修改时关闭/取消走二次确认，确认后才关闭；
 * - 删除单品走二次确认后调用 deleteGarment 并 emit deleted。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ArcoVue, { Message, Modal } from '@arco-design/web-vue'
import type { GarmentItem } from '@/types/garment'

const mocks = vi.hoisted(() => ({
  updateGarment: vi.fn(),
  deleteGarment: vi.fn(),
  push: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))

vi.mock('@/api/garments', async () => {
  const actual = await vi.importActual<typeof import('@/api/garments')>('@/api/garments')
  return {
    ...actual,
    updateGarment: mocks.updateGarment,
    deleteGarment: mocks.deleteGarment,
  }
})

import GarmentDetailDialog from '../GarmentDetailDialog.vue'

function makeItem(overrides: Partial<GarmentItem> = {}): GarmentItem {
  return {
    id: 1,
    name: '黑色百褶短裙',
    category: 'skirt',
    color: '黑色',
    image_path: 'garments/1.png',
    thumb_path: 'garments/thumbs/1.jpg',
    source_inspiration_id: 'insp-1',
    source_blogger_id: 3,
    source_blogger_name: '测试博主',
    source_file_path: 'images/a.jpg',
    extraction_job_id: 7,
    extraction_method: 'redraw',
    created_at: '2026-12-18T00:00:00Z',
    updated_at: '2026-12-18T00:00:00Z',
    ...overrides,
  }
}

async function settle() {
  await flushPromises()
  await nextTick()
  await nextTick()
}

function bodyButtons(): HTMLButtonElement[] {
  return Array.from(document.body.querySelectorAll('button'))
}

function findButton(text: string): HTMLButtonElement {
  const hit = bodyButtons().find((b) => (b.textContent || '').includes(text))
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function setNameInput(value: string) {
  const input = Array.from(document.body.querySelectorAll('input')).find(
    (el) => (el as HTMLInputElement).value === '黑色百褶短裙',
  ) as HTMLInputElement | undefined
  if (!input) throw new Error('找不到名称输入框')
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

type ConfirmOpts = { onOk?: () => Promise<void> | void }

describe('GarmentDetailDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    document.body.innerHTML = ''
    vi.spyOn(Message, 'success').mockImplementation(() => ({}) as never)
    vi.spyOn(Message, 'error').mockImplementation(() => ({}) as never)
    vi.spyOn(Message, 'warning').mockImplementation(() => ({}) as never)
  })

  afterEach(() => {
    vi.restoreAllMocks()
    document.body.innerHTML = ''
  })

  it('修改名称并保存：调用 updateGarment，emit updated', async () => {
    const item = makeItem()
    const updated = { ...item, name: '藏青格纹短裙' }
    mocks.updateGarment.mockResolvedValue(updated)
    const wrapper = mount(GarmentDetailDialog, {
      props: { visible: true, garment: item },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    const inputValues = Array.from(document.body.querySelectorAll('input')).map(
      (el) => (el as HTMLInputElement).value,
    )
    expect(inputValues).toContain('黑色百褶短裙')
    setNameInput('藏青格纹短裙')
    await settle()
    findButton('保存修改').click()
    await settle()

    expect(mocks.updateGarment).toHaveBeenCalledWith(1, {
      name: '藏青格纹短裙',
      category: 'skirt',
      color: '黑色',
    })
    expect(wrapper.emitted('updated')?.[0]).toEqual([updated])
    wrapper.unmount()
  })

  it('未保存修改时关闭弹窗需二次确认', async () => {
    vi.spyOn(Modal, 'confirm').mockImplementation(() => ({}) as never)
    const wrapper = mount(GarmentDetailDialog, {
      props: { visible: true, garment: makeItem() },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    setNameInput('改过的名字')
    await settle()
    findButton('关闭').click()
    await settle()

    const confirmSpy = vi.mocked(Modal.confirm)
    expect(confirmSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('update:visible')).toBeUndefined()
    const opts = confirmSpy.mock.calls[0]?.[0] as ConfirmOpts
    opts?.onOk?.()
    await settle()
    expect(wrapper.emitted('update:visible')?.[0]).toEqual([false])
    wrapper.unmount()
  })

  it('删除单品：二次确认后调用 deleteGarment 并 emit deleted', async () => {
    mocks.deleteGarment.mockResolvedValue(undefined)
    let captured: ConfirmOpts | null = null
    vi.spyOn(Modal, 'confirm').mockImplementation(((opts: ConfirmOpts) => {
      captured = opts
      return {} as never
    }) as never)
    const wrapper = mount(GarmentDetailDialog, {
      props: { visible: true, garment: makeItem() },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    findButton('删除单品').click()
    await settle()
    expect(captured).toBeTruthy()
    await captured!.onOk?.()
    await settle()

    expect(mocks.deleteGarment).toHaveBeenCalledWith(1)
    expect(wrapper.emitted('deleted')?.[0]).toEqual([1])
    expect(wrapper.emitted('update:visible')?.at(-1)).toEqual([false])
    wrapper.unmount()
  })
})
