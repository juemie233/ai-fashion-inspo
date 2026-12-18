/** f2 博主独立排期卡片：关系说明、候选过滤与操作接线。 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  loadSchedules: vi.fn(),
  createSchedule: vi.fn(),
  updateSchedule: vi.fn(),
  deleteSchedule: vi.fn(),
  runNow: vi.fn(),
  loadStatus: vi.fn(),
  loadAuthors: vi.fn(),
}))

const schedules = ref([
  {
    id: 3,
    author_sec_user_id: 'sec-a',
    author_name: '里香',
    enabled: true,
    interval_minutes: 4320,
    since_days: null,
    last_run_at: null,
    next_run_at: null,
    last_task_id: null,
    run_count: 0,
    last_error: 'f2 用户库中没有这个账号',
    created_at: '2026-12-18T00:00:00Z',
    updated_at: '2026-12-18T00:00:00Z',
  },
])
const authors = ref({
  available: true,
  f2_dir: 'C:/f2',
  filter_active: true,
  registered: [
    {
      nickname: '里香',
      sec_user_id: 'sec-a',
      aweme_count: 1,
      materials: 2,
      blogger_id: 1,
      blogger_name: '里香',
      profile_url: '',
    },
    {
      nickname: '另一博主',
      sec_user_id: 'sec-b',
      aweme_count: 3,
      materials: 4,
      blogger_id: 2,
      blogger_name: '另一博主',
      profile_url: '',
    },
  ],
  unknown: [],
  registered_count: 2,
  unknown_count: 0,
  note: '',
})

vi.mock('@/composables/useF2AuthorSchedules', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/composables/useF2AuthorSchedules')>()
  return {
    ...actual,
    useF2AuthorSchedules: () => ({
      schedules,
      loading: ref(false),
      creating: ref(false),
      updatingId: ref(null),
      togglingId: ref(null),
      runningId: ref(null),
      deletingId: ref(null),
      loadSchedules: mocks.loadSchedules,
      createSchedule: mocks.createSchedule,
      updateSchedule: mocks.updateSchedule,
      deleteSchedule: mocks.deleteSchedule,
      runNow: mocks.runNow,
    }),
  }
})

vi.mock('@/composables/useF2Import', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/composables/useF2Import')>()
  return {
    ...actual,
    useF2Import: () => ({
      status: ref({ fetch_since_days: 14, reason: '' }),
      f2Authors: authors,
      authorsLoading: ref(false),
      loadStatus: mocks.loadStatus,
      loadAuthors: mocks.loadAuthors,
    }),
  }
})

import F2AuthorScheduleCard from '../F2AuthorScheduleCard.vue'

const ATableStub = defineComponent({
  name: 'ATable',
  props: {
    columns: { type: Array, default: () => [] },
    data: { type: Array, default: () => [] },
  },
  setup(props) {
    return () =>
      h(
        'div',
        { class: 'table-stub' },
        (props.data as Array<Record<string, unknown>>).map((record, rowIndex) =>
          h(
            'div',
            { class: 'row', key: rowIndex },
            (props.columns as Array<Record<string, unknown>>).map((column) => {
              const render = column.render as
                ((args: { record: Record<string, unknown> }) => unknown) | undefined
              return h(
                'span',
                { class: `cell-${String(column.dataIndex)}` },
                render
                  ? (render({ record }) as ReturnType<typeof h>)
                  : String(record[String(column.dataIndex)] ?? ''),
              )
            }),
          ),
        ),
      )
  },
})

const stubs = {
  ACard: defineComponent({
    name: 'ACard',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  ASpin: defineComponent({
    name: 'ASpin',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  AForm: defineComponent({
    name: 'AForm',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  AFormItem: defineComponent({
    name: 'AFormItem',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  ASelect: defineComponent({
    name: 'ASelect',
    props: { options: { type: Array, default: () => [] } },
    template: '<div class="select-stub" />',
  }),
  AInputNumber: defineComponent({
    name: 'AInputNumber',
    template: '<input class="number-stub" />',
  }),
  ASwitch: defineComponent({
    name: 'ASwitch',
    template: '<span class="switch-stub" />',
  }),
  AButton: defineComponent({
    name: 'AButton',
    emits: ['click'],
    render() {
      return h('button', { onClick: () => this.$emit('click') }, this.$slots.default?.())
    },
  }),
  ATable: ATableStub,
  AEmpty: defineComponent({
    name: 'AEmpty',
    props: { description: { type: String, default: '' } },
    template: '<div class="empty-stub">{{ description }}</div>',
  }),
  AModal: defineComponent({
    name: 'AModal',
    render() {
      return h('div', { class: 'modal-stub' }, this.$slots.default?.())
    },
  }),
}

describe('F2AuthorScheduleCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.runNow.mockResolvedValue(true)
    mocks.loadSchedules.mockResolvedValue(undefined)
    mocks.loadStatus.mockResolvedValue(undefined)
    mocks.loadAuthors.mockResolvedValue(undefined)
  })

  it('说明独立排期与全局的关系，并渲染排期与候选数量', async () => {
    const wrapper = mount(F2AuthorScheduleCard, { global: { stubs } })
    await flushPromises()

    expect(wrapper.text()).toContain('停用后该博主彻底停止自动获取')
    expect(wrapper.text()).toContain('删除排期后才恢复全局')
    expect(wrapper.text()).toContain('已单独配置 1 位；可排期 1 位')
    expect(wrapper.text()).toContain('里香')
    expect(wrapper.text()).toContain('继承全局')
    expect(wrapper.text()).toContain('f2 用户库中没有这个账号')
  })

  it('立即执行按钮调用 runNow(scheduleId)', async () => {
    const wrapper = mount(F2AuthorScheduleCard, { global: { stubs } })
    await flushPromises()

    const run = wrapper.findAll('button').find((b) => b.text().includes('立即执行'))
    expect(run).toBeTruthy()
    await run!.trigger('click')
    await flushPromises()
    expect(mocks.runNow).toHaveBeenCalledWith(3)
  })
})
