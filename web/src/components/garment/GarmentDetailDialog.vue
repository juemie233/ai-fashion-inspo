<script setup lang="ts">
/** 单品详情弹窗：成品图 ↔ 来源素材并排对比、编辑名称/类目/颜色、删除。 */

import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Message, Modal } from '@arco-design/web-vue'
import { deleteGarment, garmentImageUrl, updateGarment } from '@/api/garments'
import { getFileUrl } from '@/api/inspirations'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatDateTime } from '@/utils/format'
import { GARMENT_CATEGORY_OPTIONS, garmentCategoryLabel } from '@/constants/garment'
import type { GarmentCategory, GarmentItem } from '@/types/garment'

const props = defineProps<{
  visible: boolean
  garment: GarmentItem | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'updated', item: GarmentItem): void
  (e: 'deleted', id: number): void
}>()

const router = useRouter()
const saving = ref(false)
const deleting = ref(false)

const form = reactive<{ name: string; category: GarmentCategory; color: string }>({
  name: '',
  category: 'other',
  color: '',
})

function syncForm(item: GarmentItem | null) {
  form.name = item?.name ?? ''
  form.category = (item?.category ?? 'other') as GarmentCategory
  form.color = item?.color ?? ''
}

watch(
  () => [props.visible, props.garment?.id] as const,
  ([visible]) => {
    if (visible) syncForm(props.garment)
  },
  { immediate: true },
)

const imageUrl = computed(() => garmentImageUrl(props.garment?.image_path))
const sourceUrl = computed(() => {
  const path = props.garment?.source_file_path || props.garment?.source_thumbnail_path
  return path ? getFileUrl(path) : ''
})
const dirty = computed(() => {
  const g = props.garment
  if (!g) return false
  return (
    form.name.trim() !== g.name ||
    form.category !== g.category ||
    (form.color ?? '') !== (g.color ?? '')
  )
})

function forceClose() {
  emit('update:visible', false)
}

function close() {
  const g = props.garment
  if (g && dirty.value) {
    Modal.confirm({
      title: '放弃未保存的修改？',
      content: '当前单品的修改尚未保存，关闭后将丢失。',
      okText: '放弃修改',
      cancelText: '继续编辑',
      okButtonProps: { status: 'danger' },
      onOk: () => forceClose(),
    })
    return
  }
  forceClose()
}

async function save() {
  const g = props.garment
  if (!g || saving.value) return
  const name = form.name.trim()
  if (!name) {
    Message.warning('单品名称不能为空')
    return
  }
  saving.value = true
  try {
    const updated = await updateGarment(g.id, {
      name,
      category: form.category,
      color: form.color.trim(),
    })
    Message.success('已保存')
    emit('updated', updated)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

function openSource() {
  const id = props.garment?.source_inspiration_id
  if (!id) return
  forceClose()
  void router.push({ name: 'detail', params: { id } })
}

function confirmDelete() {
  const g = props.garment
  if (!g || deleting.value) return
  Modal.confirm({
    title: '删除这件单品？',
    content: `将永久删除「${g.name}」及其图片文件，此操作不可恢复。`,
    okText: '确认删除',
    cancelText: '取消',
    okButtonProps: { status: 'danger' },
    onOk: async () => {
      deleting.value = true
      try {
        await deleteGarment(g.id)
        Message.success('单品已删除')
        emit('deleted', g.id)
        forceClose()
      } catch (e) {
        Message.error(getApiErrorMessage(e, '删除失败'))
      } finally {
        deleting.value = false
      }
    },
  })
}
</script>

<template>
  <a-modal
    :visible="visible"
    :width="860"
    :footer="false"
    title="单品详情"
    unmount-on-close
    @cancel="close"
  >
    <div v-if="garment" class="garment-detail">
      <div class="compare-row">
        <div class="preview-box">
          <div class="preview-label">单品图</div>
          <div class="preview-img">
            <img :src="imageUrl" :alt="garment.name" />
          </div>
        </div>
        <div class="preview-box">
          <div class="preview-label">来源素材</div>
          <div class="preview-img">
            <img v-if="sourceUrl" :src="sourceUrl" alt="来源素材" />
            <a-empty v-else description="来源素材已不存在" />
          </div>
        </div>
      </div>

      <div class="meta-row">
        <span>类目：{{ garmentCategoryLabel(garment.category) }}</span>
        <span v-if="garment.source_blogger_name">来源博主：{{ garment.source_blogger_name }}</span>
        <span>入库时间：{{ formatDateTime(garment.created_at) }}</span>
        <a-link v-if="garment.source_inspiration_id" @click="openSource">查看来源素材</a-link>
      </div>

      <div class="edit-form">
        <div class="field">
          <label>单品名称</label>
          <a-input v-model="form.name" :max-length="128" show-word-limit placeholder="单品名称" />
        </div>
        <div class="field">
          <label>类目</label>
          <a-select v-model="form.category" :options="GARMENT_CATEGORY_OPTIONS" />
        </div>
        <div class="field">
          <label>颜色</label>
          <a-input v-model="form.color" :max-length="32" placeholder="如：黑色" />
        </div>
      </div>

      <div class="dialog-footer">
        <a-button status="danger" :loading="deleting" @click="confirmDelete">删除单品</a-button>
        <span style="flex: 1" />
        <a-button @click="close">关闭</a-button>
        <a-button type="primary" :loading="saving" :disabled="!dirty" @click="save"
          >保存修改</a-button
        >
      </div>
    </div>
  </a-modal>
</template>

<style scoped>
.garment-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.compare-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.preview-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.preview-label {
  font-size: 12px;
  color: var(--ink-3);
}
.preview-img {
  aspect-ratio: 1 / 1;
  background: #fff;
  border: 1px solid var(--sheet-2);
  border-radius: var(--radius-md);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}
.preview-img img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  font-size: 12px;
  color: var(--ink-3);
  align-items: center;
}
.edit-form {
  display: grid;
  grid-template-columns: 1.4fr 1fr 0.8fr;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--ink-3);
}
.dialog-footer {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
