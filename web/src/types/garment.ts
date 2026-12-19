/** 服饰鞋履单品提取与独立素材库类型（2026-12-18）。 */

export type GarmentCategory =
  'upper' | 'dress' | 'skirt' | 'pants' | 'outerwear' | 'shoes' | 'bag' | 'accessory' | 'other'

type GarmentJobStatus = 'pending' | 'running' | 'done' | 'failed' | 'cancelled'

export interface GarmentExtractItemPayload {
  name: string
  category?: GarmentCategory | null
  color?: string | null
  features?: string[]
}

export interface GarmentExtractResponse {
  job_id: number
  task_id: number
  item_count: number
  message: string
}

interface GarmentCandidate {
  filename: string
  url: string
  thumb_url: string
  name: string
  category: GarmentCategory
  color: string
  features: string[]
  status: 'ok' | 'error' | string
  error?: string | null
  confirmed: boolean
  garment_id: number | null
}

export interface GarmentExtractionJob {
  id: number
  status: GarmentJobStatus
  inspiration_id: string | null
  blogger_id: number | null
  total_items: number
  done_items: number
  error: string | null
  method: string
  model_key: string
  candidates: GarmentCandidate[]
  source_file_path: string | null
  source_thumbnail_path: string | null
  source_blogger_name: string | null
  created_at: string
  updated_at: string
}

export interface GarmentConfirmCandidate {
  filename: string
  name?: string
  category?: GarmentCategory
  color?: string
}

export interface GarmentConfirmResponse {
  garment_ids: number[]
  count: number
  message: string
}

export interface GarmentItem {
  id: number
  name: string
  category: GarmentCategory
  color: string
  image_path: string
  thumb_path: string | null
  source_inspiration_id: string | null
  source_blogger_id: number | null
  source_blogger_name?: string | null
  source_thumbnail_path?: string | null
  source_file_path?: string | null
  extraction_job_id: number | null
  extraction_method: string
  created_at: string
  updated_at: string
}

export interface GarmentListResponse {
  items: GarmentItem[]
  total: number
  page: number
  size: number
}

export interface GarmentListParams {
  page?: number
  size?: number
  category?: string
  blogger_id?: number
  source_inspiration_id?: string
  q?: string
}

export interface GarmentUpdatePayload {
  name?: string
  category?: GarmentCategory
  color?: string
}
