<script setup lang="ts">
/** 服饰鞋履素材库（独立单品素材）：网格浏览、类目/博主/关键词筛选、详情编辑与删除。 */

import { onMounted, ref } from 'vue'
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

async function searchBloggers(search = '') {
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
    const fetched = (data.items ?? []).map((b) => ({ label: b.name, value: b.id }))
    if (search) {
      bloggerOptions.value = fetched
      return
    }
    // 保留当前已选博主（可能不在常用前 50 里），避免下拉显示成 ID
    const merged = [...fetched]
    const currentId = bloggerId.value
    if (currentId != null && !merged.some((o) => o.value === currentId)) {
      const existing = bloggerOptions.value.find((o) => o.value === currentId)
      merged.unshift(existing ?? { label: `博主 #${currentId}`, value: currentId })
    }
    bloggerOptions.value = merged
  } catch {
    /* 博主下拉加载失败不影响列表浏览 */
  } finally {
    bloggersLoading.value = false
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

function onRefresh() {
  void loadGarments()
  Message.success('已刷新')
}

onMounted(() => {
  const routeBlogger = Number(route.query.blogger_id)
  if (Number.isFinite(routeBlogger) && routeBlogger > 0) {
    bloggerId.value = routeBlogger
  }
  void searchBloggers()
  void loadGarments()
})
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
          @press-enter="applyFilters"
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
