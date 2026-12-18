<script setup lang="ts">
/** 姿势选择器：从姿势图库（ai-pose-gallery-zh 只读代理）里挑一个姿势去换。
 *
 * 与「参考图选择器」的区别：参考图是**主体**（人物/服装，可多选），姿势是**要换成的姿态**
 * （单选，只传 id）。选中后由参数面板把它交给提交接口，后端在生成时把姿势图作为
 * **最后一张参考图**上传（提示词约定「第 1 张是主体、最后一张是姿势」）。
 *
 * 数据走本机后端 `/api/pose-gallery`（后端已代理源站并缓存；缩略图也由后端按
 * 已缓存原图生成本地 JPEG，避免浏览器逐张直连第三方源站）。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { getApiErrorMessage } from '@/utils/apiError'
import {
  fetchPoseGalleryMeta,
  fetchPoses,
  fetchRandomPose,
  type PoseGalleryMeta,
  type PoseItem,
} from '@/api/poseGallery'

const props = defineProps<{
  visible: boolean
  /** 当前已选姿势 id（打开时高亮；空串=未选） */
  selectedId?: string
  /** 多选模式（云端 Seedream 一次选多个姿态） */
  multiple?: boolean
  /** 多选模式打开时已选的姿势 id */
  selectedIds?: string[]
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'select', pose: PoseItem): void
  (e: 'selectMultiple', poses: PoseItem[]): void
}>()

/** 每页张数：40 张 5 列 ≈ 8 行，一屏能看两页的量 */
const PAGE_SIZE = 40

const items = ref<PoseItem[]>([])
const meta = ref<PoseGalleryMeta | null>(null)
const loading = ref(false)
/** 加载更多（与筛选请求分开：避免筛选返回时把「加载更多」的转圈状态带错） */
const loadingMore = ref(false)
const error = ref('')
const page = ref(1)
/** 多选模式：按选择顺序保存（选满 maxSelect 后不再加） */
const multiSelected = ref<PoseItem[]>([])
const multiIds = ref<string[]>([])
const MAX_SELECT = 10
const hasMore = ref(false)
const total = ref(0)
/** 「随机」按钮加载态（防连点抽多个） */
const randomLoading = ref(false)

/** 请求序号：快速切筛选/搜索时，只允许最新一次响应落地（旧响应会污染新结果）。 */
let requestSeq = 0

const keyword = ref('')
const system = ref('')
const category = ref('')
const angle = ref('')

const systemOptions = computed(() =>
  (meta.value?.systems ?? []).map((f) => ({ label: `${f.name}（${f.count}）`, value: f.name })),
)
const categoryOptions = computed(() =>
  (meta.value?.categories ?? []).map((f) => ({ label: `${f.name}（${f.count}）`, value: f.name })),
)
const angleOptions = computed(() =>
  (meta.value?.angles ?? []).map((f) => ({ label: `${f.name}（${f.count}）`, value: f.name })),
)

/** 打开时：清筛选 + 拉元信息与第一页（筛选不跨次残留）。 */
watch(
  () => props.visible,
  (open) => {
    if (!open) return
    keyword.value = ''
    system.value = ''
    category.value = ''
    angle.value = ''
    multiIds.value = (props.selectedIds ?? []).slice(0, MAX_SELECT)
    multiSelected.value = []
    void loadMeta()
    void load(1)
  },
)

async function loadMeta(): Promise<void> {
  if (meta.value) return
  try {
    meta.value = await fetchPoseGalleryMeta()
  } catch {
    // 元信息失败不阻塞列表：下拉为空、列表照常按关键字搜
    meta.value = null
  }
}

async function load(target: number): Promise<void> {
  // 加载更多互斥：慢网连点不会把同一页 append 两次；筛选第一页在飞时也不允许
  // 追加下一页（否则新筛选的 page 2 会拼到旧筛选的列表上）
  if (target > 1 && (loadingMore.value || loading.value)) return
  const seq = ++requestSeq
  if (target > 1) loadingMore.value = true
  else loading.value = true
  error.value = ''
  try {
    const data = await fetchPoses({
      q: keyword.value.trim() || undefined,
      system: system.value || undefined,
      category: category.value || undefined,
      angle: angle.value || undefined,
      page: target,
      size: PAGE_SIZE,
    })
    // 已发起更新的筛选/搜索：这次响应作废，否则旧筛选结果会覆盖新结果
    if (seq !== requestSeq) return
    items.value = target === 1 ? data.items : [...items.value, ...data.items]
    total.value = data.total
    page.value = target
    hasMore.value = data.items.length >= PAGE_SIZE && items.value.length < data.total
  } catch (e) {
    if (seq !== requestSeq) return
    error.value = getApiErrorMessage(e, '加载姿势失败')
    Message.error(error.value)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      loadingMore.value = false
    } else if (target > 1) {
      // 过期的「加载更多」也要释放互斥，避免后续分页被永久卡住
      loadingMore.value = false
    }
  }
}

/** 关键字回车/点搜索：回到第 1 页。 */
function onSearch(value?: unknown): void {
  if (typeof value === 'string') keyword.value = value
  void load(1)
}

/** 下拉筛选变化：回到第 1 页。 */
function onFilterChange(): void {
  void load(1)
}

function onSelect(pose: PoseItem): void {
  if (props.multiple) {
    if (multiIds.value.includes(pose.id)) {
      multiIds.value = multiIds.value.filter((id) => id !== pose.id)
      multiSelected.value = multiSelected.value.filter((p) => p.id !== pose.id)
    } else if (multiIds.value.length >= MAX_SELECT) {
      Message.warning(`最多选择 ${MAX_SELECT} 个姿态`)
      return
    } else {
      multiIds.value = [...multiIds.value, pose.id]
      multiSelected.value = [...multiSelected.value, pose]
    }
    return
  }
  emit('select', pose)
  emit('update:visible', false)
}

/** 卡片上的使用次数：0 显示「未用」，避免一片「已用 0 次」噪音。 */
function usageLabel(pose: PoseItem): string {
  const count = pose.usage_count ?? 0
  return count > 0 ? `已用 ${count} 次` : '未用'
}

/**
 * 按当前筛选随机选一个姿势（本地单选：选中即关闭；云端多选：加入已选、留在弹窗）。
 *
 * 排除规则：单选时排除当前已选姿势（筛选里只剩它时后端会允许返回它自己，避免
 * 「点随机直接报没有匹配」）；多选时最多重试 3 次，避开已选中的姿势。
 */
async function onRandom(): Promise<void> {
  if (randomLoading.value) return
  randomLoading.value = true
  try {
    const attempts = props.multiple ? 3 : 1
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const pose = await fetchRandomPose({
        q: keyword.value.trim() || undefined,
        system: system.value || undefined,
        category: category.value || undefined,
        angle: angle.value || undefined,
        // 单选才排除已选；多选靠下面的重试避开
        exclude: !props.multiple && total.value > 1 ? props.selectedId || undefined : undefined,
      })
      if (props.multiple && multiIds.value.includes(pose.id)) continue
      if (props.multiple) {
        if (multiIds.value.length >= MAX_SELECT) {
          Message.warning(`最多选择 ${MAX_SELECT} 个姿态`)
          return
        }
        multiIds.value = [...multiIds.value, pose.id]
        multiSelected.value = [...multiSelected.value, pose]
        Message.success(`随机加入姿势：${pose.name}`)
        return
      }
      emit('select', pose)
      emit('update:visible', false)
      return
    }
    Message.info('随机到的姿势都已在已选列表中，换个筛选再试')
  } catch (e) {
    Message.error(getApiErrorMessage(e, '随机选择姿势失败'))
  } finally {
    randomLoading.value = false
  }
}

function confirmMulti(): void {
  if (!multiSelected.value.length) {
    Message.warning('请至少选择 1 个姿态')
    return
  }
  emit('selectMultiple', multiSelected.value.slice())
  emit('update:visible', false)
}
</script>

<template>
  <a-modal
    :visible="visible"
    title="选择姿势（换姿势）"
    :width="900"
    :footer="false"
    unmount-on-close
    @cancel="emit('update:visible', false)"
  >
    <div class="pose-toolbar">
      <a-input-search
        v-model="keyword"
        placeholder="搜姿势名称 / 分类 / 编号"
        allow-clear
        style="width: 240px"
        @search="onSearch"
        @press-enter="onSearch"
      />
      <a-select
        v-model="system"
        :options="systemOptions"
        placeholder="全部体系"
        allow-clear
        size="small"
        style="width: 190px"
        @change="onFilterChange"
      />
      <a-select
        v-model="category"
        :options="categoryOptions"
        placeholder="全部分类"
        allow-clear
        size="small"
        style="width: 150px"
        @change="onFilterChange"
      />
      <a-select
        v-model="angle"
        :options="angleOptions"
        placeholder="全部角度"
        allow-clear
        size="small"
        style="width: 130px"
        @change="onFilterChange"
      />
      <a-button
        size="small"
        :loading="randomLoading"
        title="按当前筛选随机选一个姿势"
        @click="onRandom"
      >
        随机
      </a-button>
      <span class="pose-hint">共 {{ total }} 个姿势</span>
    </div>
    <div class="pose-note">{{ meta?.note || '图片来自 ai-pose-gallery-zh（个人本地使用）' }}</div>

    <a-spin :loading="loading && !items.length" style="display: block; width: 100%">
      <div v-if="error && !items.length" class="pose-empty">{{ error }}</div>
      <div v-else-if="!items.length && !loading" class="pose-empty">
        没有匹配的姿势，换个关键字或清空筛选试试。
      </div>
      <div v-else class="pose-grid">
        <button
          v-for="pose in items"
          :key="pose.id"
          type="button"
          class="pose-card"
          :class="{ 'is-selected': multiple ? multiIds.includes(pose.id) : pose.id === selectedId }"
          :title="`${pose.name} · ${pose.angle} · ${usageLabel(pose)}`"
          @click="onSelect(pose)"
        >
          <img :src="pose.thumb_url" :alt="pose.name" loading="lazy" decoding="async" />
          <span class="pose-card-meta">{{ pose.name }}</span>
          <span class="pose-card-sub">{{ pose.category }} · {{ pose.angle }}</span>
          <span class="pose-card-usage" :class="{ 'is-used': (pose.usage_count ?? 0) > 0 }">
            {{ usageLabel(pose) }}
          </span>
        </button>
      </div>
    </a-spin>

    <div v-if="hasMore && !loading" class="pose-more">
      <a-button size="small" :loading="loadingMore" @click="load(page + 1)">加载更多</a-button>
    </div>

    <div v-if="multiple" class="pose-multi-bar">
      <span>已选 {{ multiIds.length }}/{{ MAX_SELECT }} 个姿态</span>
      <a-button type="primary" size="small" @click="confirmMulti">确定选择</a-button>
    </div>
  </a-modal>
</template>

<style scoped>
.pose-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.pose-hint {
  margin-left: auto;
  color: var(--color-text-3);
  font-size: 12px;
}

.pose-note {
  margin-bottom: 10px;
  color: var(--color-text-3);
  font-size: 12px;
}

.pose-empty {
  padding: 40px 0;
  text-align: center;
  color: var(--color-text-3);
  font-size: 13px;
}

.pose-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 10px;
  max-height: 62vh;
  max-height: 62dvh;
  overflow-y: auto;
}

.pose-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0;
  border: 2px solid transparent;
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--color-fill-2);
  cursor: pointer;
  text-align: left;
}

.pose-card:hover {
  border-color: rgb(var(--primary-3));
}

.pose-card.is-selected {
  border-color: rgb(var(--primary-6));
}

.pose-card img {
  width: 100%;
  height: 150px;
  object-fit: cover;
  display: block;
  background: var(--sheet-2);
}

.pose-card-meta,
.pose-card-sub {
  padding: 0 6px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.pose-card-meta {
  color: var(--color-text-1);
  font-size: 12px;
}

.pose-card-sub {
  color: var(--color-text-3);
  font-size: 11px;
}

/* 使用次数（项目中该姿势被出图用过的批次数）：用户高频姿势高亮，未用灰字 */
.pose-card-usage {
  padding: 0 6px 5px;
  color: var(--color-text-3);
  font-size: 11px;
}

.pose-card-usage.is-used {
  color: rgb(var(--primary-6));
  font-weight: 600;
}

.pose-more {
  margin-top: 10px;
  text-align: center;
}

@media (max-width: 767px) {
  .pose-grid {
    grid-template-columns: repeat(3, 1fr);
  }
}
</style>

<style scoped>
.pose-multi-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--color-border-2);
  font-size: 13px;
}
</style>
