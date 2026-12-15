/* eslint-disable vue/one-component-per-file -- 单文件内聚最小宿主组件，模拟 FaceScanView 的 v-model + 重载接线 */

/**
 * 人脸页「未匹配人脸 / 聚合分组」Tab 切换人物类型的重载接线回归。
 *
 * 候选列表的乱序响应由 `useFaceUnmatchedAssign` / `useFaceClusterGroups` 的请求代际
 * 保护兜底；这里锁住视图侧接线：点选「职业模特」时必须先通过 v-model 把类型更新为
 * model，再触发 `loadAssignOptions`，否则 composable 会按旧类型（blogger）拉候选，
 * 依旧会出现「选了模特却拿到博主候选」的串型。
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'
import ArcoVue from '@arco-design/web-vue'
import FaceUnmatchedTab from '../FaceUnmatchedTab.vue'
import FaceClusterTab from '../FaceClusterTab.vue'

type Kind = 'blogger' | 'model'

function mountUnmatchedHost() {
  const seenKinds: Kind[] = []
  const Host = defineComponent({
    setup() {
      const kind = ref<Kind>('blogger')
      const loadAssignOptions = () => {
        seenKinds.push(kind.value)
      }
      return () =>
        h(FaceUnmatchedTab, {
          assignKind: kind.value,
          'onUpdate:assignKind': (value: Kind) => {
            kind.value = value
          },
          items: [],
          loading: false,
          page: 1,
          total: 0,
          checked: new Set<number>(),
          assignOptions: [],
          assignLoading: false,
          assigning: false,
          filterOption: () => true,
          onLoadAssignOptions: loadAssignOptions,
        })
    },
  })
  return { wrapper: mount(Host, { global: { plugins: [ArcoVue] } }), seenKinds }
}

function mountClusterHost() {
  const seenKinds: Kind[] = []
  const Host = defineComponent({
    setup() {
      const kind = ref<Kind>('blogger')
      const personId = ref<number | undefined>(undefined)
      const loadAssignOptions = () => {
        seenKinds.push(kind.value)
      }
      return () =>
        h(FaceClusterTab, {
          clusterTask: null,
          clusterGroups: [],
          clusterTotal: 0,
          clusterPage: 1,
          clusterLoading: false,
          clustering: false,
          expandedGroupId: null,
          groupDetailItems: [],
          groupDetailTotal: 0,
          groupDetailPage: 1,
          groupDetailLoading: false,
          groupChecked: new Set<number>(),
          groupActionBusy: false,
          assignOptions: [],
          assignLoading: false,
          busy: false,
          filterOption: () => true,
          clusterAssignKind: kind.value,
          'onUpdate:clusterAssignKind': (value: Kind) => {
            kind.value = value
          },
          clusterAssignPersonId: personId.value,
          'onUpdate:clusterAssignPersonId': (value: number | undefined) => {
            personId.value = value
          },
          onLoadAssignOptions: loadAssignOptions,
        })
    },
  })
  return { wrapper: mount(Host, { global: { plugins: [ArcoVue] } }), seenKinds }
}

describe('人脸指派人物类型切换的候选重载接线', () => {
  it('未匹配人脸 Tab：切到「职业模特」先更新类型再触发候选重载', async () => {
    const { wrapper, seenKinds } = mountUnmatchedHost()

    await wrapper.find('input[type="radio"][value="model"]').setValue(true)
    await nextTick()

    expect(seenKinds).toEqual(['model'])
    wrapper.unmount()
  })

  it('聚合分组 Tab：切到「职业模特」先更新类型再触发候选重载', async () => {
    const { wrapper, seenKinds } = mountClusterHost()

    await wrapper.find('input[type="radio"][value="model"]').setValue(true)
    await nextTick()

    expect(seenKinds).toEqual(['model'])
    wrapper.unmount()
  })
})
