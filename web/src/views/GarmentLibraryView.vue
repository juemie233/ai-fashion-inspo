<script setup lang="ts">
/** 服饰鞋履素材库（独立单品素材）：网格浏览、类目/博主/关键词筛选、详情编辑与删除。 */

import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { fetchGarments } from '@/api/garments'
import GarmentCard from '@/components/garment/GarmentCard.vue'
import GarmentDetailDialog from '@/components/garment/GarmentDetailDialog.vue'
import { getApiErrorMessage } from '@/utils/apiError'
import { GARMENT_CATEGORY_OPTIONS } from '@/constants/garment'
import type { GarmentItem } from '@/types/garment'

const PAGE_SIZE = 24

const route = useRoute()

const items = ref<GarmentItem[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const error = ref('')

const category = ref<string>('')
const keyword = ref('')
const bloggerId = ref<number | undefined>(undefined)

const bloggerOptions = ref<Array<{ label: string; value: number }>>([])
const bloggersLoading = ref(false)

const detailVisible = ref(false)
const selected = ref<GarmentItem | null>(null)

let loadSeq = 0
let bloggerSearchSeq = 0

function buildParams(targetPage: number) {
  return {
    page: targetPage,
    size: PAGE_SIZE,
    category: category.value || undefined,
    q: keyword.value.trim() || undefined,
    blogger_id: bloggerId.value,
  }
}

async function loadGarments() {
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  try {
    const res = await fetchGarments(buildParams(page.value))
    if (seq !== loadSeq) return
    items.value = res.items ?? []
    total.value = res.total ?? 0
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = getApiErrorMessage(e, '加载服饰单品失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 补全某个博主的名称（URL 直达筛选时下拉初始只有占位「博主 #id」） */
async function loadBloggerName(id: number) {
  const existing = bloggerOptions.value.find((o) => o.value === id)
  if (existing && existing.label !== `博主 #${id}`) return
  try {
    const { data } = await apiClient.get<{ name?: string }>(`/bloggers/${id}`)
    if (!data?.name) return
    const idx = bloggerOptions.value.findIndex((o) => o.value === id)
    if (idx >= 0) bloggerOptions.value.splice(idx, 1, { label: data.name, value: id })
    else bloggerOptions.value.unshift({ label: data.name, value: id })
  } catch {
    /* 名称补全失败保留占位，不影响筛选 */
  }
}

async function searchBloggers(search = '') {
  const seq = ++bloggerSearchSeq
  bloggersLoading.value = true
  try {
    const params: Record<string, string | number> = { page: 1, size: search ? 20 : 50 }
    if (search) {
      params.search = search
    } else {
      params.sort = 'count'
      params.order = 'desc'
    }
    const { data } = await apiClient.get<{
      items?: Array<{ id: number; name: string }>
    }>('/bloggers', { params })
    if (seq !== bloggerSearchSeq) return
    const fetched = (data.items ?? []).map((b) => ({ label: b.name, value: b.id }))
    // 保留当前已选博主（可能不在搜索结果/常用前 50 里），避免下拉显示成 ID
    const currentId = bloggerId.value
    const merged = [...fetched]
    if (currentId != null && !merged.some((o) => o.value === currentId)) {
      const existing = bloggerOptions.value.find((o) => o.value === currentId)
      merged.unshift(existing ?? { label: `博主 #${currentId}`, value: currentId })
    }
    bloggerOptions.value = merged
  } catch {
    /* 博主下拉加载失败不影响列表浏览 */
  } finally {
    if (seq === bloggerSearchSeq) bloggersLoading.value = false
  }
}

function applyFilters() {
  page.value = 1
  void loadGarments()
}

function clearFilters() {
  category.value = ''
  keyword.value = ''
  bloggerId.value = undefined
  page.value = 1
  void loadGarments()
}

function onPageChange(p: number) {
  page.value = p
  void loadGarments()
}

function openDetail(item: GarmentItem) {
  selected.value = item
  detailVisible.value = true
}

function onUpdated(updated: GarmentItem) {
  const idx = items.value.findIndex((x) => x.id === updated.id)
  if (idx >= 0) items.value.splice(idx, 1, updated)
  if (selected.value?.id === updated.id) selected.value = updated
}

function onDeleted(id: number) {
  items.value = items.value.filter((x) => x.id !== id)
  total.value = Math.max(0, total.value - 1)
  if (selected.value?.id === id) selected.value = null
  // 当前页删空后回退一页
  if (items.value.length === 0 && page.value > 1) {
    page.value -= 1
  }
  void loadGarments()
}

async function onRefresh() {
  await loadGarments()
  if (!error.value) Message.success('已刷新')
}

onMounted(() => {
  const routeBlogger = Number(route.query.blogger_id)
  if (Number.isFinite(routeBlogger) && routeBlogger > 0) {
    bloggerId.value = routeBlogger
    void loadBloggerName(routeBlogger)
  }
  void searchBloggers()
  void loadGarments()
})

// 同页 query 变化（如从别处带 ?blogger_id= 跳入或浏览器前进后退）：同步筛选并重载
watch(
  () => route.query.blogger_id,
  (raw) => {
    const id = Number(raw)
    const next = Number.isFinite(id) && id > 0 ? id : undefined
    if (next === bloggerId.value) return
    bloggerId.value = next
    if (next != null) void loadBloggerName(next)
    applyFilters()
  },
)
</script>

<template>
  <div class="garment-library">
    <div class="page-head">
      <div>
        <h2>服饰鞋履素材库</h2>
        <p class="subtitle">
          从博主穿搭图提取的单品素材（独立于原素材库）。在素材详情页或人物详情页点击「提取服饰单品」生成候选并确认入库。
        </p>
      </div>
      <a-button :loading="loading" @click="onRefresh">刷新</a-button>
    </div>

    <a-card size="small" class="filter-card">
      <div class="filter-bar">
        <a-select
          v-model="category"
          placeholder="全部类目"
          allow-clear
          style="width: 140px"
          :options="GARMENT_CATEGORY_OPTIONS"
          @change="applyFilters"
        />
        <a-select
          v-model="bloggerId"
          placeholder="按来源博主筛选"
          allow-clear
          allow-search
          :loading="bloggersLoading"
          :options="bloggerOptions"
          style="width: 200px"
          @search="searchBloggers"
          @change="applyFilters"
        />
        <a-input-search
          v-model="keyword"
          placeholder="按单品名称搜索"
          allow-clear
          style="width: 240px"
          @search="applyFilters"
        />
        <a-button v-if="category || bloggerId != null || keyword" type="text" @click="clearFilters">
          清空筛选
        </a-button>
        <span class="total-text">共 {{ total }} 件</span>
      </div>
    </a-card>

    <a-alert v-if="error" type="error" :title="error" style="margin-bottom: 12px">
      <template #action>
        <a-button size="small" @click="loadGarments">重试</a-button>
      </template>
    </a-alert>

    <a-spin :loading="loading" style="display: block; min-height: 200px">
      <a-empty
        v-if="!loading && items.length === 0 && !error"
        description="还没有服饰单品素材：去素材详情页或人物详情页，对一张博主全身穿搭图点击「提取服饰单品」"
      />
      <div v-else class="garment-grid">
        <GarmentCard v-for="item in items" :key="item.id" :item="item" @open="openDetail" />
      </div>
    </a-spin>

    <div v-if="total > PAGE_SIZE" class="pagination-row">
      <a-pagination :current="page" :page-size="PAGE_SIZE" :total="total" @change="onPageChange" />
    </div>

    <GarmentDetailDialog
      v-model:visible="detailVisible"
      :garment="selected"
      @updated="onUpdated"
      @deleted="onDeleted"
    />
  </div>
</template>

<style scoped>
.garment-library {
  padding: 16px 20px 32px;
  max-width: 1400px;
  margin: 0 auto;
}
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.page-head h2 {
  margin: 0 0 4px;
  font-size: 20px;
}
.subtitle {
  margin: 0;
  font-size: 12px;
  color: var(--ink-3);
}
.filter-card {
  margin-bottom: 12px;
}
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.total-text {
  margin-left: auto;
  font-size: 12px;
  color: var(--ink-3);
}
.garment-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: 14px;
}
.pagination-row {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}
</style>
