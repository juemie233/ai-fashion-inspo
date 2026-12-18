<script setup lang="ts">
/** 合集选择器弹窗：把素材加入某个手动合集；支持现场新建。
 *
 * 被「素材库批量操作栏」与「素材详情页」共用。智能合集不可选（内容由条件
 * 动态决定，设计契约禁止手动加入）。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  addToCollection,
  createCollection,
  fetchCollections,
  type CollectionOut,
} from '@/api/collections'
import { getApiErrorMessage } from '@/utils/apiError'

const props = defineProps<{
  visible: boolean
  /** 待加入的素材 ID 列表 */
  inspirationIds: string[]
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  /** 加入成功（含新建后直接加入）后触发，供调用方刷新列表 */
  (e: 'added', collectionId: number, addedCount: number): void
}>()

const collections = ref<CollectionOut[]>([])
const loading = ref(false)
const submitting = ref(false)
const selectedId = ref<number | null>(null)
const creating = ref(false)
const newName = ref('')
const newDesc = ref('')

/**
 * 可加入素材的合集：手动合集与半智能合集，排除**分类节点**。
 *
 * 分类节点 = 同步维护的一级节点（如「抖音入库自动收藏」）或已经有子收藏夹的合集——
 * 后端对它们直接 400（见 collection_service._require_container），所以这里也不列出来，
 * 否则用户选中后只会拿到一句报错。素材要放进具体的二级收藏夹。
 */
const manualCollections = computed(() =>
  collections.value.filter(
    (c) =>
      (c.kind === 'manual' || c.semi_manual) &&
      !(c.parent_id === null && c.auto_source) &&
      !c.child_count,
  ),
)

watch(
  () => props.visible,
  async (v) => {
    if (!v) return
    selectedId.value = null
    creating.value = false
    newName.value = ''
    newDesc.value = ''
    loading.value = true
    try {
      collections.value = await fetchCollections()
    } catch {
      Message.error('加载合集列表失败')
    } finally {
      loading.value = false
    }
  },
)

async function confirmCreateAndAdd() {
  const name = newName.value.trim()
  if (!name) {
    Message.warning('请输入合集名称')
    return
  }
  submitting.value = true
  try {
    const created = await createCollection({ name, description: newDesc.value.trim() || null })
    Message.success(`已创建合集「${name}」`)
    const added = await addIn(created.id)
    if (added) emit('added', created.id, added)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '创建合集失败'))
  } finally {
    submitting.value = false
  }
}

/** 加入已选合集，返回加入数量（失败返回 0） */
async function addIn(collectionId: number): Promise<number | null> {
  submitting.value = true
  try {
    const { added } = await addToCollection(collectionId, props.inspirationIds)
    Message.success(`已加入 ${added} 个素材`)
    emit('update:visible', false)
    return added
  } catch (e) {
    Message.error(getApiErrorMessage(e, '加入合集失败'))
    return null
  } finally {
    submitting.value = false
  }
}

function confirmAdd() {
  if (selectedId.value === null) {
    Message.warning('请选择一个合集')
    return
  }
  void addIn(selectedId.value)
}
</script>

<template>
  <!--宽度必须用 `:width`，**不能**写成 style="width: 480px"：
       Arco 只把 `:width`/`:modal-style` 合并进 .arco-modal（mergedModalStyle），而裸 `style`
       会由 $attrs 透传到 `.arco-modal-container`——那是 `position: fixed; left: 0; width: 100%`
       的全屏容器（见 Arco modal.js 的 mergeProps(..., $attrs)）。被写上 width 后整层容器只剩
       左侧 480px 宽，弹窗就贴到网页最左边了（2026-10-01 用户报的就是这个，实测容器内联样式
       变成 "z-index: 1001; width: 480px;"）。回归用例见 __tests__/CollectionPickerModal.test.ts。 -->
  <a-modal
    :visible="visible"
    :width="480"
    title="加入合集"
    @update:visible="emit('update:visible', $event)"
  >
    <a-spin :loading="loading" style="display: block">
      <div v-if="manualCollections.length > 0 && !creating" class="collection-options">
        <div
          v-for="c in manualCollections"
          :key="c.id"
          class="collection-option"
          :class="{ selected: selectedId === c.id }"
          @click="selectedId = c.id"
        >
          <span class="collection-name">{{ c.name }}</span>
          <span class="collection-count">{{ c.item_count ?? 0 }} 个素材</span>
        </div>
      </div>
      <a-empty v-else-if="!creating" description="还没有手动合集" style="padding: 12px 0" />

      <a-button v-if="!creating" size="small" long @click="creating = true">＋ 新建合集</a-button>

      <div v-if="creating" class="create-form">
        <a-input v-model="newName" placeholder="合集名称（1~50 字）" allow-clear max-length="50" />
        <a-input v-model="newDesc" placeholder="描述（可选）" allow-clear />
        <div style="display: flex; gap: 8px; justify-content: flex-end">
          <a-button size="small" @click="creating = false">返回选择</a-button>
        </div>
      </div>
    </a-spin>

    <template #footer>
      <div style="display: flex; justify-content: flex-end; gap: 8px">
        <a-button size="small" @click="emit('update:visible', false)">取消</a-button>
        <a-button
          v-if="creating"
          size="small"
          type="primary"
          :loading="submitting"
          @click="confirmCreateAndAdd"
        >
          创建并加入
        </a-button>
        <a-button
          v-else
          size="small"
          type="primary"
          :loading="submitting"
          :disabled="selectedId === null"
          @click="confirmAdd"
        >
          加入（{{ inspirationIds.length }} 个素材）
        </a-button>
      </div>
    </template>
  </a-modal>
</template>

<style scoped>
.collection-options {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 8px;
  max-height: 280px;
  overflow-y: auto;
}
.collection-option {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.collection-option:hover {
  background: var(--sheet-2);
}
.collection-option.selected {
  border-color: var(--pine);
  background: var(--sheet-2);
}
.collection-icon {
  font-size: 14px;
}
.collection-name {
  flex: 1;
  font-size: 13px;
}
.collection-count {
  font-size: 12px;
  color: var(--ink-3);
}
.create-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
}
</style>
