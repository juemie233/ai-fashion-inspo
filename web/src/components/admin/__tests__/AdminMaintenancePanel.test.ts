/**
 * AdminMaintenancePanel（数据维护 · 重置所有数据）测试。
 *
 * 这是全站最高危操作：必须三步确认（按钮 → Popconfirm → 输入 DELETE），
 * 成功后刷新模型/标签 store 并提示快照保留 7 天；失败给中文提示且不刷新、
 * 不误报成功；取消要能完整退出并清空已输入的确认文字。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  resetAllData: vi.fn(),
  refreshModels: vi.fn(),
  tagsLoad: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock('@/api/admin', () => ({ resetAllData: mocks.resetAllData }))
vi.mock('@/stores/aiModels', () => ({
  useAiModelsStore: () => ({ refreshModels: mocks.refreshModels }),
}))
vi.mock('@/stores/tags', () => ({
  useTagsStore: () => ({ load: mocks.tagsLoad }),
}))
vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import AdminMaintenancePanel from '../AdminMaintenancePanel.vue'

function mountPanel() {
  return mount(AdminMaintenancePanel, {
    global: { plugins: [ArcoVue] },
    attachTo: document.body,
  })
}

type PanelWrapper = ReturnType<typeof mountPanel>

function findButton(wrapper: PanelWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().includes(text))
  expect(hit, `应存在按钮「${text}」`).toBeTruthy()
  return hit!
}

/** 走完前两步：点击初始按钮 → 在 Popconfirm 中确认，进入输入 DELETE 的最后确认 */
async function advanceToFinalStep(wrapper: PanelWrapper) {
  await findButton(wrapper, '重置所有数据').trigger('click')
  await nextTick()
  const popconfirm = wrapper.findComponent({ name: 'Popconfirm' })
  expect(popconfirm.exists()).toBe(true)
  popconfirm.vm.$emit('ok')
  await nextTick()
}

function findConfirmInput(wrapper: PanelWrapper) {
  return wrapper.find<HTMLInputElement>('input[placeholder="输入 DELETE"]')
}

async function advanceToReadyConfirm(wrapper: PanelWrapper) {
  await advanceToFinalStep(wrapper)
  const input = findConfirmInput(wrapper)
  expect(input.exists()).toBe(true)
  await input.setValue('DELETE')
  await nextTick()
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  mocks.resetAllData.mockReset()
  mocks.resetAllData.mockResolvedValue({
    message: '所有数据已重置',
    snapshot: '/storage/_pre_reset_snapshot/20261215_101010_000000',
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('AdminMaintenancePanel 展示与三步确认', () => {
  it('展示不可恢复说明、快照保留 7 天、备份入口与三步确认提示', () => {
    const wrapper = mountPanel()
    const text = wrapper.text()

    expect(text).toContain('重置所有数据')
    expect(text).toContain('危险操作')
    expect(text).toContain('不可恢复')
    expect(text).toContain('快照')
    expect(text).toContain('7 天')
    expect(text).toContain('任务管理')
    expect(text).toContain('三步确认')
    expect(text).toContain('DELETE')
    expect(mocks.resetAllData).not.toHaveBeenCalled()
  })

  it('三步确认完整走通：按钮 → Popconfirm → 输入 DELETE，成功后调用并刷新', async () => {
    const wrapper = mountPanel()

    // 第 1 步：点击初始按钮进入第一次确认
    await findButton(wrapper, '重置所有数据').trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('第一次确认：确定要删除所有数据吗？')
    const popconfirm = wrapper.findComponent({ name: 'Popconfirm' })
    expect(popconfirm.exists()).toBe(true)
    expect(popconfirm.props('content')).toContain('不可恢复')

    // 第 2 步：Popconfirm 确认后进入输入 DELETE 的最后确认
    popconfirm.vm.$emit('ok')
    await nextTick()
    expect(wrapper.text()).toContain('最后确认')
    expect(findButton(wrapper, '确认重置').attributes('disabled')).toBeDefined()

    // 第 3 步：输入 DELETE 后才允许执行
    await findConfirmInput(wrapper).setValue('DELETE')
    await nextTick()
    expect(findButton(wrapper, '确认重置').attributes('disabled')).toBeUndefined()
    await findButton(wrapper, '确认重置').trigger('click')
    await flushPromises()

    expect(mocks.resetAllData).toHaveBeenCalledTimes(1)
    expect(mocks.refreshModels).toHaveBeenCalledTimes(1)
    expect(mocks.tagsLoad).toHaveBeenCalledWith(true)
    expect(wrapper.emitted('reset')).toHaveLength(1)
    expect(mocks.message.success).toHaveBeenCalledTimes(1)
    const successText = String(mocks.message.success.mock.calls[0][0])
    expect(successText).toContain('所有数据已重置')
    expect(successText).toContain('快照')
    expect(successText).toContain('7 天')
    // 成功后收起确认步骤，回到可再次执行的初始状态
    expect(wrapper.text()).not.toContain('最后确认')
    expect(findButton(wrapper, '重置所有数据').attributes('disabled')).toBeUndefined()
    expect(mocks.message.error).not.toHaveBeenCalled()
  })

  it('输入错误文字（大小写敏感）时确认按钮禁用，直接触发也不发请求', async () => {
    const wrapper = mountPanel()
    await advanceToFinalStep(wrapper)
    await findConfirmInput(wrapper).setValue('delete')
    await nextTick()

    expect(findButton(wrapper, '确认重置').attributes('disabled')).toBeDefined()
    // 事件守卫兜底：即使绕过禁用按钮（如回车）也不会调用接口
    const vm = wrapper.vm as unknown as { executeReset: () => Promise<void> }
    await vm.executeReset()
    expect(mocks.resetAllData).not.toHaveBeenCalled()
    expect(mocks.message.success).not.toHaveBeenCalled()
  })
})

describe('AdminMaintenancePanel 取消与失败', () => {
  it('第一次确认取消：回到初始状态且不调用接口', async () => {
    const wrapper = mountPanel()
    await findButton(wrapper, '重置所有数据').trigger('click')
    await nextTick()

    wrapper.findComponent({ name: 'Popconfirm' }).vm.$emit('cancel')
    await nextTick()

    expect(wrapper.text()).not.toContain('第一次确认')
    expect(findButton(wrapper, '重置所有数据').attributes('disabled')).toBeUndefined()
    expect(mocks.resetAllData).not.toHaveBeenCalled()
  })

  it('最后确认点「取消」：退出并清空已输入文字，再次进入不残留 DELETE', async () => {
    const wrapper = mountPanel()
    await advanceToReadyConfirm(wrapper)
    await findButton(wrapper, '取消').trigger('click')
    await nextTick()

    expect(wrapper.text()).not.toContain('最后确认')
    expect(findButton(wrapper, '重置所有数据').attributes('disabled')).toBeUndefined()
    expect(mocks.resetAllData).not.toHaveBeenCalled()

    // 再次进入最后确认：输入框应为空（上次的 DELETE 不应残留）
    await advanceToFinalStep(wrapper)
    expect(findConfirmInput(wrapper).element.value).toBe('')
    expect(findButton(wrapper, '确认重置').attributes('disabled')).toBeDefined()
  })

  it('重置失败：显示后端中文错误，不刷新 store、不 emit reset，并恢复初始状态', async () => {
    mocks.resetAllData.mockRejectedValueOnce({
      response: { data: { detail: '数据库正忙，请稍后重试' } },
    })
    const wrapper = mountPanel()
    await advanceToReadyConfirm(wrapper)
    await findButton(wrapper, '确认重置').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('数据库正忙，请稍后重试')
    expect(mocks.message.success).not.toHaveBeenCalled()
    expect(mocks.refreshModels).not.toHaveBeenCalled()
    expect(mocks.tagsLoad).not.toHaveBeenCalled()
    expect(wrapper.emitted('reset')).toBeUndefined()
    // 回到可重试的初始状态，不残留「正在删除」或确认步骤
    expect(wrapper.text()).not.toContain('正在删除所有数据')
    expect(wrapper.text()).not.toContain('最后确认')
    expect(findButton(wrapper, '重置所有数据').attributes('disabled')).toBeUndefined()
  })

  it('重置失败且无 detail 时回退中文兜底文案', async () => {
    mocks.resetAllData.mockRejectedValueOnce({})
    const wrapper = mountPanel()
    await advanceToReadyConfirm(wrapper)
    await findButton(wrapper, '确认重置').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('重置所有数据失败')
  })
})

describe('AdminMaintenancePanel 重置中状态与快照提示', () => {
  it('请求进行中显示加载态与中文进度提示，期间不误报成功', async () => {
    mocks.resetAllData.mockReset()
    let resolveReset!: (v: unknown) => void
    mocks.resetAllData.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveReset = resolve
      }),
    )
    const wrapper = mountPanel()
    await advanceToReadyConfirm(wrapper)
    await findButton(wrapper, '确认重置').trigger('click')
    await nextTick()

    expect(findButton(wrapper, '重置所有数据').classes()).toContain('arco-btn-loading')
    expect(wrapper.text()).toContain('正在删除所有数据')
    expect(mocks.message.success).not.toHaveBeenCalled()
    expect(mocks.refreshModels).not.toHaveBeenCalled()

    resolveReset({ message: '所有数据已重置', snapshot: null })
    await flushPromises()

    expect(mocks.refreshModels).toHaveBeenCalledTimes(1)
    expect(mocks.tagsLoad).toHaveBeenCalledWith(true)
    // 快照生成失败（snapshot=null）时不能谎称「已保留 7 天」
    expect(mocks.message.success).toHaveBeenCalledWith('所有数据已重置')
  })
})
