/** 服饰鞋履单品类目中文标签与下拉选项（与后端 GARMENT_CATEGORIES 一一对应）。 */

import type { GarmentCategory } from '@/types/garment'

const GARMENT_CATEGORY_LABELS: Record<GarmentCategory, string> = {
  upper: '上装',
  dress: '连衣裙',
  skirt: '半身裙',
  pants: '裤装',
  outerwear: '外套',
  shoes: '鞋履',
  bag: '包袋',
  accessory: '配饰',
  other: '其他',
}

const GARMENT_CATEGORY_KEYS = Object.keys(GARMENT_CATEGORY_LABELS) as GarmentCategory[]

export const GARMENT_CATEGORY_OPTIONS = GARMENT_CATEGORY_KEYS.map((value) => ({
  value,
  label: GARMENT_CATEGORY_LABELS[value],
}))

/** 类目中文标签（未知值原样返回，避免历史脏数据显示空白）。 */
export function garmentCategoryLabel(category: string | null | undefined): string {
  if (!category) return '其他'
  return GARMENT_CATEGORY_LABELS[category as GarmentCategory] ?? category
}

/** 提取任务状态中文文案 */
export const GARMENT_JOB_STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  running: '提取中',
  done: '生成完成',
  failed: '提取失败',
  cancelled: '已取消',
}
