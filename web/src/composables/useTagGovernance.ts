/** 标签治理的数据层：颜色剥离 / 新标签观察名单 / 别名建议 / 标签洞察。
 *
 * 为什么单独一层：这四个入口共用同一批接口，且都要处理「loading / 逐条失败 / 操作后刷新」；
 * 放进组件里会让每个面板重复一遍状态机。组件只渲染，动作与错误提示都收敛到这里。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { batchDeleteTags, fetchTagTrend, fetchTagsGrouped, mergeTags } from '@/api/tags'
import type { TagItem } from '@/api/tags'
import {
  fetchAliasSuggestions,
  fetchTagCooccurrence,
  fetchWatchList,
  keepWatchTags,
  mergeTagsBatch,
  stripColorApply,
  stripColorDryRun,
  type ColorStripPreview,
  type WatchTag,
} from '@/api/tagAdvanced'
import { getApiErrorMessage } from '@/utils/apiError'
import { useTagEvents } from '@/composables/useTagEvents'
import { useTagMerge } from '@/composables/useTagMerge'

// 标签变更事件是模块级单例总线，四个入口共用一份引用即可
const { notifyTagChanged } = useTagEvents()
import { MERGE_SIMILARITY, summarizeUsage, USAGE_BUCKETS } from '@/utils/tagGovernance'
import type { TagDuplicatePair } from '@/types/tag'

/** 颜色前缀剥离：先 preview 再 apply（apply 写历史，可回滚） */
export function useColorStrip() {
  const category = ref('item_type')
  const previewing = ref(false)
  const applying = ref(false)
  const preview = ref<ColorStripPreview | null>(null)
  // 请求序号：切换类别/重新预览后，旧请求的迟到响应必须丢弃
  let previewRequestSeq = 0

  // 切换治理类别后，旧类别的预览统计不能再作为执行确认依据
  watch(category, () => {
    previewRequestSeq += 1
    preview.value = null
    previewing.value = false
  })

  /** 预览里「会动手」的数量（重命名 + 合并） */
  const actionable = computed(() =>
    preview.value ? preview.value.renamed + preview.value.merged : 0,
  )

  async function runPreview(): Promise<void> {
    const seq = ++previewRequestSeq
    const targetCategory = category.value
    previewing.value = true
    preview.value = null
    try {
      const result = await stripColorDryRun({ category: targetCategory })
      if (seq !== previewRequestSeq || category.value !== targetCategory) return
      preview.value = result
      if (actionable.value === 0) {
        Message.info('这个类别里没有需要剥离颜色前缀的标签')
      }
    } catch (e) {
      if (seq === previewRequestSeq) {
        Message.error(getApiErrorMessage(e, '预览失败'))
      }
    } finally {
      if (seq === previewRequestSeq) previewing.value = false
    }
  }

  async function runApply(): Promise<boolean> {
    if (!preview.value || preview.value.category !== category.value) {
      Message.warning('请先预览当前类别的影响面，再执行剥离')
      return false
    }
    applying.value = true
    try {
      const result = await stripColorApply({ category: category.value })
      if (result.renamed + result.merged === 0) {
        Message.info('没有需要处理的标签（可能已被处理过）')
        return false
      }
      Message.success(
        `已剥离：重命名 ${result.renamed} · 合并 ${result.merged} · ` +
          `重指向关联 ${result.links_repointed} · 补建颜色关联 ${result.color_links_added}`,
      )
      preview.value = null
      // 一次剥离会改名/合并上千个标签，具体 id 拿不到 → 广播「批量编辑」，让别处整体刷新
      notifyTagChanged({ type: 'batch-edited' })
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '执行失败'))
      return false
    } finally {
      applying.value = false
    }
  }

  return { category, previewing, applying, preview, actionable, runPreview, runApply }
}

/** 新标签观察名单：列出可删可保留的 AI 新标签 */
export function useWatchList() {
  const days = ref(7)
  const maxUsage = ref(1)
  const loading = ref(false)
  const busy = ref(false)
  const items = ref<WatchTag[]>([])
  const selected = ref<number[]>([])
  const cutoff = ref('')
  /** 真实命中数（列表按 limit 截断，items.length 只是本次返回条数） */
  const total = ref(0)
  /** 每页条数 */
  const PAGE_SIZE = 200
  /** 本地列表还没到 total 就还有更多 */
  const hasMore = computed(() => items.value.length < total.value)

  /** 加载观察名单（append=true 追加，用于「加载更多」） */
  async function load(append = false): Promise<void> {
    loading.value = true
    try {
      const offset = append ? items.value.length : 0
      const data = await fetchWatchList({
        days: days.value,
        max_usage: maxUsage.value,
        limit: PAGE_SIZE,
        offset,
      })
      items.value = append ? [...items.value, ...data.items] : data.items
      cutoff.value = data.cutoff
      total.value = data.total ?? data.items.length
      if (!append) selected.value = []
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载观察名单失败'))
    } finally {
      loading.value = false
    }
  }

  /** 从本地列表移除已处理的标签（不重拉 200 条，保留滚动位置） */
  function removeLocal(ids: number[]): void {
    const removed = new Set(ids)
    items.value = items.value.filter((item) => !removed.has(item.id))
    total.value = Math.max(0, total.value - ids.length)
    selected.value = selected.value.filter((id) => !removed.has(id))
  }

  function onSelectionChange(keys: (string | number)[]): void {
    selected.value = keys.map(Number)
  }

  /** 确认保留：source 改 manual，之后不再进名单 */
  async function doKeep(): Promise<boolean> {
    if (selected.value.length === 0) return false
    busy.value = true
    try {
      const ids = [...selected.value]
      const result = await keepWatchTags(ids)
      Message.success(`已确认保留 ${result.kept} 个（改为手动标签，不再进观察名单）`)
      if (result.kept === ids.length) {
        removeLocal(ids)
      } else {
        // 部分标签可能已被并发改成 manual；重拉当前页保证列表/总数准确
        await load()
      }
      notifyTagChanged({ type: 'updated', tagIds: ids })
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '确认保留失败'))
      return false
    } finally {
      busy.value = false
    }
  }

  async function doDelete(): Promise<boolean> {
    if (selected.value.length === 0) return false
    busy.value = true
    try {
      const ids = [...selected.value]
      await batchDeleteTags(ids)
      Message.success(`已删除 ${ids.length} 个标签`)
      removeLocal(ids)
      notifyTagChanged({ type: 'deleted', tagIds: ids })
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '删除失败'))
      return false
    } finally {
      busy.value = false
    }
  }

  return {
    days,
    maxUsage,
    loading,
    busy,
    items,
    selected,
    cutoff,
    total,
    hasMore,
    load,
    onSelectionChange,
    doKeep,
    doDelete,
  }
}

/** 别名建议：只列 0.60~0.75 的同义变体（≥0.75 的重复对走「重复标签」面板） */
export function useAliasSuggestions() {
  /** 两侧都存在的配对（后端类型允许 null，实际只会返回两侧都有的） */
  type Pair = TagDuplicatePair & {
    tag_a: NonNullable<TagDuplicatePair['tag_a']>
    tag_b: NonNullable<TagDuplicatePair['tag_b']>
  }

  const loading = ref(false)
  const busy = ref(false)
  const pairs = ref<Pair[]>([])
  const dismissed = ref<Set<string>>(new Set())
  const { merge: mergeAndKeepAlias } = useTagMerge()

  function pairKey(pair: Pair): string {
    return `${pair.tag_a.id}-${pair.tag_b.id}`
  }

  const suggestions = computed(() =>
    pairs.value
      .filter((pair) => pair.similarity < MERGE_SIMILARITY)
      .filter((pair) => !dismissed.value.has(pairKey(pair))),
  )

  async function load(): Promise<void> {
    loading.value = true
    try {
      // 专门的区间接口：0.60~0.75 的「同义变体」（区间过滤在后端截断之前，
      // 复用 /tags/duplicates 会拿到全 ≥0.75 的重复对、过滤后为空）
      const data = await fetchAliasSuggestions({ min_similarity: 0.6, max_similarity: 0.75 })
      const raw = data.pairs ?? []
      pairs.value = raw.filter((pair): pair is Pair => Boolean(pair.tag_a && pair.tag_b))
    } catch (e) {
      Message.error(getApiErrorMessage(e, '扫描失败'))
    } finally {
      loading.value = false
    }
  }

  function ignore(pair: Pair): void {
    dismissed.value = new Set([...dismissed.value, pairKey(pair)])
  }

  /** 把 tag_b 合并进 tag_a 并保留 tag_b 旧名为别名（同时迁移素材关联）。
   *
   * 当前数据模型禁止别名与已有标签同名，因此“只登记别名、保留原标签”不可实现；
   * 要保留旧名归一化，只能在删除 tag_b 的同一流程里将其关联并入 tag_a。
   */
  async function makeAlias(pair: Pair): Promise<boolean> {
    busy.value = true
    try {
      const { ok } = await mergeAndKeepAlias(pair.tag_b.id, pair.tag_a.id, pair.tag_b.name)
      if (!ok) return false
      ignore(pair)
      return true
    } finally {
      busy.value = false
    }
  }

  /** 直接把 tag_b 合并进 tag_a（素材关联一并指过去） */
  async function doMerge(pair: Pair): Promise<boolean> {
    busy.value = true
    try {
      await mergeTags(pair.tag_b.id, pair.tag_a.id)
      Message.success(`已把「${pair.tag_b.name}」合并到「${pair.tag_a.name}」`)
      ignore(pair)
      notifyTagChanged({ type: 'merged', tagIds: [pair.tag_b.id], targetId: pair.tag_a.id })
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '合并失败'))
      return false
    } finally {
      busy.value = false
    }
  }

  return { loading, busy, suggestions, pairKey, load, ignore, makeAlias, doMerge }
}

/** 标签洞察：使用趋势（月）+ 常一起出现的标签 */
export function useTagInsight() {
  const loading = ref(false)
  const trend = ref<Array<{ bucket: string; count: number }>>([])
  const cooccurrence = ref<Array<{ id: number; name: string; category: string; count: number }>>([])
  const materials = ref(0)
  const tagId = ref<number | null>(null)

  /** 只画最近 6 个月，避免长尾把柱子压平 */
  const recentTrend = computed(() => trend.value.slice(-6))
  /** 柱子高度基准（相对最大值） */
  const maxCount = computed(() => Math.max(1, ...recentTrend.value.map((p) => p.count)))

  async function load(id: number): Promise<void> {
    tagId.value = id
    loading.value = true
    try {
      const [trendData, cooc] = await Promise.all([
        fetchTagTrend(id, 'month'),
        fetchTagCooccurrence(id, 8),
      ])
      trend.value = trendData.trend ?? []
      cooccurrence.value = cooc.items ?? []
      materials.value = cooc.materials ?? 0
    } catch (e) {
      // 小卡是辅助信息：失败不打断主流程
      Message.error(getApiErrorMessage(e, '加载标签洞察失败'))
      trend.value = []
      cooccurrence.value = []
    } finally {
      loading.value = false
    }
  }

  /** 跟随选中标签自动加载（组件里直接传 tag ref） */
  function follow(tag: import('vue').Ref<TagItem | null>): void {
    watch(
      () => tag.value?.id,
      (id) => {
        if (id) {
          void load(id)
        } else {
          trend.value = []
          cooccurrence.value = []
        }
      },
      { immediate: true },
    )
  }

  return { loading, trend, cooccurrence, materials, recentTrend, maxCount, load, follow }
}

/** 长尾标签：按用量分桶 + 批量合并/删除（数据一次性加载后在内存里分桶） */
export function useLongTailTags() {
  /** 只渲染前这么多行（22k 规模下全渲染会卡） */
  const PREVIEW_LIMIT = 200

  const allTags = ref<TagItem[]>([])
  const loading = ref(false)
  const busy = ref(false)
  const bucket = ref('one')
  const selected = ref<number[]>([])
  const targetKeyword = ref('')

  const buckets = computed(() => summarizeUsage(allTags.value))

  const filtered = computed(() => {
    const range = USAGE_BUCKETS.find((x) => x.key === bucket.value)
    if (!range) return []
    return allTags.value
      .filter((tag) => {
        const usage = tag.usage_count ?? 0
        return usage >= range.min && usage <= range.max
      })
      .sort((a, b) => (a.usage_count ?? 0) - (b.usage_count ?? 0) || a.name.localeCompare(b.name))
  })

  const visibleRows = computed(() => filtered.value.slice(0, PREVIEW_LIMIT))

  /** 合并目标：按名称精确匹配（避免一次渲染两万多个选项） */
  const targetTag = computed(() => {
    const keyword = targetKeyword.value.trim()
    if (!keyword) return null
    return allTags.value.find((tag) => tag.name === keyword) ?? null
  })

  const selectedRows = computed(() =>
    allTags.value.filter((tag) => selected.value.includes(tag.id)),
  )

  async function load(): Promise<void> {
    loading.value = true
    try {
      const groups = await fetchTagsGrouped()
      allTags.value = groups.flatMap((group) => group.tags)
      selected.value = []
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载标签失败'))
    } finally {
      loading.value = false
    }
  }

  function onBucketChange(value: string | number | boolean): void {
    bucket.value = String(value)
    selected.value = []
  }

  function onSelectionChange(keys: (string | number)[]): void {
    selected.value = keys.map(Number)
  }

  async function doMerge(): Promise<boolean> {
    const target = targetTag.value
    if (!target) {
      Message.warning('请先把「合并到」填成某个已存在的标签名（精确匹配）')
      return false
    }
    const sources = selectedRows.value.filter((tag) => tag.id !== target.id)
    if (sources.length === 0) {
      Message.warning('没有可合并的标签')
      return false
    }
    busy.value = true
    try {
      // 一次请求合并全部源标签（后端逐个合并并回报失败项）；不再 200 次串行 HTTP
      const result = await mergeTagsBatch(
        sources.map((tag) => tag.id),
        target.id,
      )
      Message.success(
        `已合并 ${result.merged} 个到「${target.name}」` +
          (result.failed.length
            ? `，${result.failed.length} 个失败（${result.failed[0].reason}）`
            : ''),
      )
      if (result.merged > 0) {
        // 只移除真正合并成功的源标签；失败项必须留在列表里供重试/排查。
        const failedIds = new Set(result.failed.map((f) => Number(f.id)))
        const mergedIds = new Set(sources.map((tag) => tag.id).filter((id) => !failedIds.has(id)))
        if (result.target_usage_count != null) {
          target.usage_count = result.target_usage_count
        }
        allTags.value = allTags.value.filter((tag) => !mergedIds.has(tag.id))
        selected.value = selected.value.filter((id) => !mergedIds.has(id))
        notifyTagChanged({
          type: 'merged',
          tagIds: [...mergedIds],
          targetId: target.id,
        })
      }
      return result.merged > 0
    } catch (e) {
      Message.error(getApiErrorMessage(e, '批量合并失败'))
      return false
    } finally {
      busy.value = false
    }
  }

  async function doDelete(): Promise<boolean> {
    if (selected.value.length === 0) return false
    busy.value = true
    try {
      const ids = [...selected.value]
      await batchDeleteTags(ids)
      Message.success(`已删除 ${ids.length} 个标签`)
      const removed = new Set(ids)
      allTags.value = allTags.value.filter((tag) => !removed.has(tag.id))
      selected.value = []
      notifyTagChanged({ type: 'deleted', tagIds: ids })
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '删除失败'))
      return false
    } finally {
      busy.value = false
    }
  }

  return {
    PREVIEW_LIMIT,
    allTags,
    loading,
    busy,
    bucket,
    selected,
    targetKeyword,
    buckets,
    filtered,
    visibleRows,
    targetTag,
    selectedRows,
    load,
    onBucketChange,
    onSelectionChange,
    doMerge,
    doDelete,
  }
}
