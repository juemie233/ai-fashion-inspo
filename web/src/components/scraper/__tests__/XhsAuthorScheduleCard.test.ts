/** 小红书博主自动采集卡片：标题、关注同步与批量开启按钮接线。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  syncFollowing: vi.fn(),
  bulkEnable: vi.fn(),
  fetchAllHistory: vi.fn(),
  loadSchedules: vi.fn(),
  loadEligibleBloggers: vi.fn(),
}))

vi.mock('@/composables/useXhsAuthorSchedules', async () => {
  const { ref } = await import('vue')
  return {
    useXhsAuthorSchedules: () => ({
      schedules: ref([]),
      eligibleBloggers: ref([
        {
          id: 1,
          name: '测试博主',
          platform_user_id: 'uid1',
          profile_url: null,
          has_schedule: false,
          can_schedule: true,
        },
      ]),
      loading: ref(false),
      creating: ref(false),
      updatingId: ref(null),
      togglingId: ref(null),
      runningId: ref(null),
      deletingId: ref(null),
      bulkBusy: ref(false),
      fetchAllBusy: ref(false),
      syncing: ref(false),
      syncProgress: ref(0),
      syncMessage: ref(''),
      loadSchedules: mocks.loadSchedules,
      loadEligibleBloggers: mocks.loadEligibleBloggers,
      createSchedule: vi.fn(),
      updateSchedule: vi.fn(),
      deleteSchedule: vi.fn(),
      runNow: vi.fn(),
      bulkEnable: mocks.bulkEnable,
      syncFollowing: mocks.syncFollowing,
      fetchAllHistory: mocks.fetchAllHistory,
    }),
  }
})

import XhsAuthorScheduleCard from '../XhsAuthorScheduleCard.vue'

describe('XhsAuthorScheduleCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('挂载时加载排期与博主，按钮调用对应动作', async () => {
    const wrapper = mount(XhsAuthorScheduleCard, {
      global: { plugins: [ArcoVue] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('小红书博主自动采集')
    expect(mocks.loadSchedules).toHaveBeenCalled()
    expect(mocks.loadEligibleBloggers).toHaveBeenCalled()

    const syncBtn = wrapper.findAll('button').find((b) => b.text().includes('同步我的关注列表'))
    expect(syncBtn).toBeTruthy()
    await syncBtn!.trigger('click')
    expect(mocks.syncFollowing).toHaveBeenCalledTimes(1)

    const bulkBtn = wrapper.findAll('button').find((b) => b.text().includes('全部开启自动采集'))
    expect(bulkBtn).toBeTruthy()
    await bulkBtn!.trigger('click')
    expect(mocks.bulkEnable).toHaveBeenCalledWith(1440, 30)
  })
})
