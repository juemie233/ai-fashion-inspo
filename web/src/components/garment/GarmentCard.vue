<script setup lang="ts">
/** 服饰鞋履单品卡片（独立素材库网格）。 */

import { computed } from 'vue'
import { garmentImageUrl } from '@/api/garments'
import { garmentCategoryLabel } from '@/constants/garment'
import type { GarmentItem } from '@/types/garment'

const props = defineProps<{ item: GarmentItem }>()

const emit = defineEmits<{
  (e: 'open', item: GarmentItem): void
}>()

const imgSrc = computed(() => garmentImageUrl(props.item.thumb_path || props.item.image_path))
</script>

<template>
  <div
    class="garment-card"
    role="button"
    tabindex="0"
    :aria-label="`查看单品 ${item.name}`"
    @click="emit('open', item)"
    @keydown.enter.prevent="emit('open', item)"
    @keydown.space.prevent="emit('open', item)"
  >
    <div class="garment-thumb">
      <img :src="imgSrc" :alt="item.name" loading="lazy" />
    </div>
    <div class="garment-info">
      <div class="garment-name" :title="item.name">{{ item.name }}</div>
      <div class="garment-meta">
        <a-tag size="small">{{ garmentCategoryLabel(item.category) }}</a-tag>
        <span v-if="item.color" class="garment-color">{{ item.color }}</span>
      </div>
      <div v-if="item.source_blogger_name" class="garment-source">
        来源：{{ item.source_blogger_name }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.garment-card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--sheet-2);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--sheet-1);
  cursor: pointer;
  transition:
    box-shadow 0.15s ease,
    transform 0.15s ease;
}
.garment-card:hover,
.garment-card:focus-visible {
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08);
  transform: translateY(-1px);
  outline: none;
}
.garment-thumb {
  aspect-ratio: 1 / 1;
  background: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
}
.garment-thumb img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.garment-info {
  padding: 8px 10px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.garment-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.garment-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-3);
}
.garment-source {
  font-size: 11px;
  color: var(--ink-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
