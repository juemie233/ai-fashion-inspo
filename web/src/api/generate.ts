/** 本地出图（ComfyUI）API 客户端。
 *
 * 只有这里直接碰 `/api/generate/*`；组件与 composable 通过本模块，便于单测 mock。
 */

import apiClient from '@/api/client'

/** 单个出图档位的元信息（来自后端 MODEL_SPECS，前端不写死档位名与文案）。
 *
 * 不 export：只作为 {@link GenerateStatus.models_meta} 的结构使用，模块外无人引用 ——
 * 导出会被 ts-prune 判成死代码（scripts/ci/check-web-dead-code.mjs）。
 */
interface GenerateModelMeta {
  label: string
  /** 卡片短标题（云端模型名，避免五张卡片标题全相同） */
  short_label?: string | null
  /** 能力描述（随档位走后端，避免前端写死模型文案） */
  description?: string | null
  /** 角标（如「最新」） */
  badge?: string | null
  /** 方舟真实 Model ID（云端档位；本地档位为空） */
  model_id?: string | null
  kind: string
  defaults: Record<string, number | string>
  /** 无内容安全过滤的权重：前端据此打「未审查」标并提示风险 */
  uncensored?: boolean
  /** 风险说明文案（随档位走后端，避免前端各写一份） */
  notice?: string | null
  /** 执行通道：comfyui=本地；ark=豆包 Seedream 云端（默认关闭） */
  provider?: 'comfyui' | 'ark' | string
  /** 云端默认输出图估算单价（人民币，元；按尺寸分档时以 output_price_tiers 为准） */
  cost_per_image_cny?: number | null
  /** 云端每张输入图（素材图/姿态图）单价（人民币，元；0=免费） */
  cost_per_input_image_cny?: number | null
  /** 每次请求免费输入图张数（如 5.0 Pro 首张免费） */
  free_input_images?: number | null
  /** 输出图按输出像素档位计价（缺省/空数组=所有尺寸同价，用 cost_per_image_cny） */
  output_price_tiers?: CloudOutputPriceTier[] | null
  /** 是否支持 seed（云端无 seed，只存展示） */
  supports_seed?: boolean
  /** 是否支持负向词（云端无 negative，会改写进正向 prompt） */
  supports_negative?: boolean
  /** 是否需要上传素材/姿态图到云端（隐私提示） */
  requires_upload?: boolean
  /** 云端一次最多可选的姿态数（本地档位为空） */
  max_poses?: number | null
  /** 参考素材张数上限（云端最多 9 张素材 + 1 张姿态；本地 i2i 最多 10 张） */
  max_refs?: number | null
}

/** 云端输出图按像素档位的单价（来自后端 MODEL_SPECS，避免前端硬编码价格） */
export interface CloudOutputPriceTier {
  max_pixels: number
  price_cny: number
}

/** 就绪状态（ComfyUI 是否可用、模型是否就位、Ollama 占了多少显存）。 */
export interface GenerateStatus {
  ready: boolean
  reason: string | null
  comfyui: {
    version?: string
    url?: string
    vram_total_gib?: number
    vram_free_gib?: number
  }
  models: Record<string, string>
  ollama_resident: { name: string; size_gib: number }[]
  models_meta?: Record<string, GenerateModelMeta>
  /** 云端通道就绪状态（只表示已配置开关+key，不发起真实请求） */
  ark?: {
    ready: boolean
    reason: string | null
    model: string
    /** 兼容旧字段；新代码优先用 default_model / models */
    default_model?: string
    /** {档位 key: 方舟 Model ID}，便于排查实际调用模型 */
    models?: Record<string, string | null>
    base_url: string
  }
}

/** 一次出图批次。 */
export interface GenerationRun {
  id: number
  kind: string
  status: string
  prompt: string
  negative: string | null
  params: Record<string, unknown>
  model_key: string
  workflow_name: string
  workflow_hash: string
  total: number
  done: number
  failed: number
  error: string | null
  task_id: number | null
  batch_dir: string
  created_at: string | null
  /** 多姿态提交分组 id（同一次提交的多个独立批次共用；空 = 单批次） */
  group_id?: string | null
  /** 前端把多个独立批次合成一个「组批次」展示时置 true（不是后端真实批次） */
  merged?: boolean
}

/** 候选图（未入库前只存在于候选区）。 */
export interface GenerationCandidate {
  filename: string
  index: number
  seed: number
  size_bytes: number
  imported: boolean
  url: string
  /** 所属批次（多姿态合并展示时由前端注入；单批次可缺省） */
  run_id?: number
  /** 多姿态合并后的唯一选择键（`${run_id}:${filename}`）；单批次 = filename */
  select_key?: string
}

/** 任务侧信息：进度百分比 + result 里的 stage / waited_seconds。 */
export interface GenerationTaskInfo {
  id: number
  status: string
  progress: number
  result: { stage?: string; waited_seconds?: number; vram_free_gib?: number; [k: string]: unknown }
}

export interface GenerationRunDetail {
  run: GenerationRun
  items: GenerationCandidate[]
  task?: GenerationTaskInfo | null
}

export interface CreateRunPayload {
  kind?: 't2i' | 'i2i'
  prompt: string
  negative?: string
  width?: number
  height?: number
  steps?: number
  cfg?: number
  seed?: number
  count?: number
  model_key?: string
  /** 参考素材 id（i2i 必填 1~10 个） */
  reference_ids?: string[]
  /** 姿势图 id（换姿势；i2i 可选，来自姿势图库。会占一张参考额度） */
  pose_id?: string
  /** 云端专用：输出尺寸（1K/1.5K/2K 或「宽x高」；本地忽略） */
  size?: string
  /** 云端专用：是否加水印（默认关；本地忽略） */
  watermark?: boolean
  /** 多姿态提交分组：同一次提交的多个批次带同一个 32 位十六进制 id */
  group_id?: string
}

/** 生成历史的一条（列表用）。
 *
 * prompt 是**完整**描述（后端不再截断），列表列用 ellipsis 收起、展开行看全文。
 */
export interface GenerationRunBrief {
  id: number
  kind: string
  status: string
  prompt: string
  negative: string | null
  /** 生成参数快照：宽高 / 步数 / CFG / 采样器 / seed / 参考素材 id 等 */
  params: Record<string, unknown>
  model_key: string
  workflow_name: string
  total: number
  done: number
  failed: number
  error: string | null
  created_at: string | null
  updated_at: string | null
  /** 候选图缩略图（最多 4 张；目录已被清理时为空数组）—— 列表用，不算哈希 */
  candidates?: GenerationRunThumb[]
  /** 候选图总数（candidates 只是截断后的缩略图条） */
  candidate_total?: number
  /** 该批次已入库的素材张数（后端一条聚合 SQL 得出） */
  imported_count?: number
  /** 候选目录是否已被清掉（true → 前端显示「图已清理」占位） */
  files_missing?: boolean
  favorite?: boolean
  title?: string | null
  note?: string | null
  expires_at?: string | null
  /** 多姿态提交分组：有值 = 合并行（同一次提交的多个独立批次） */
  group_id?: string | null
  /** 合并行包含的批次 id（单批次行 = [id]）；展开/入库/删除按它逐批处理 */
  run_ids?: number[]
}

/** 列表里的候选缩略图（不带逐张 imported：那要算哈希，只有详情接口才做） */
interface GenerationRunThumb {
  filename: string
  thumb_url: string
  /** 合并行的缩略图知道自己属于哪个批次（点击/预览用） */
  run_id?: number
}

/** 生成历史查询参数（服务端分页 + 筛选） */
export interface GenerationHistoryQuery {
  page?: number
  size?: number
  /** 兼容老调法：等价于 size（后端已标注 deprecated） */
  limit?: number
  kind?: 't2i' | 'i2i'
  model_key?: string
  status?: string
  /** true 只看已入库；false 只看未入库 */
  has_imported?: boolean
  /** 关键字：描述或负面词 */
  q?: string
  /** 参考素材 id（精确命中） */
  reference_id?: string
  /** 只看已收藏 / 未收藏 */
  favorite?: boolean
  since?: string
  until?: string
}

interface GenerationHistoryPage {
  items: GenerationRunBrief[]
  /** 候选保留天数（前端显示「图还剩 N 天」） */
  keep_days?: number
  total: number
  page: number
  size: number
}

/** 批次标注的部分更新：`null` 表示「本次不改」，清空要走 clear_* */
export interface GenerationRunMetaPatch {
  favorite?: boolean
  title?: string | null
  note?: string | null
  clear_title?: boolean
  clear_note?: boolean
}

/** 近 N 天出图统计（历史区顶部数字卡） */
export interface GenerationRunStats {
  days: number
  runs: number
  images: number
  imported_images: number
  /** 入库率 = 入库张数 / 出图张数 */
  import_rate: number
  /** 平均耗时（秒）：含排队等待 */
  avg_duration_s: number
  failure_rate: number
  by_model: Array<{ model_key: string; runs: number; images: number }>
}

export interface PromptPreview {
  prompt: string
  parts: { text: string; source: string }[]
}

/** 本地 Qwen4 识别参考图后的图生图描述结果。 */
interface VisionPromptPreview {
  prompt: string
  model: string
  elapsed_ms: number
  image_count: number
  inspiration_ids: string[]
}

/**
 * 导出生成历史（CSV / JSON）并触发浏览器下载。
 *
 * 走 apiClient 而不是 `window.open`：只有走 axios 才会带上 `X-API-Key`（如果配置了），
 * 也能从 `content-disposition` 拿到后端生成的文件名（带时间戳）。
 * 筛选参数与列表一致——导出的一定是「当前筛出来的」。
 */
export async function exportRuns(
  fmt: 'csv' | 'json',
  filters: GenerationHistoryQuery = {},
): Promise<void> {
  // 导出不分页：显式剔除分页参数，避免把 page/size 传给后端（它也不认）
  const params: Record<string, unknown> = { fmt }
  for (const [key, value] of Object.entries(filters)) {
    if (key === 'page' || key === 'size' || key === 'limit' || value === undefined) continue
    params[key] = value
  }
  const res = await apiClient.get<Blob>('/generate/runs/export', {
    params,
    responseType: 'blob',
  })
  const disposition = (res.headers['content-disposition'] as string) || ''
  const match = disposition.match(/filename="?([^";]+)"?/)
  const filename = match?.[1] || `generate-history-${Date.now()}.${fmt}`
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export async function fetchStatus(): Promise<GenerateStatus> {
  const { data } = await apiClient.get<GenerateStatus>('/generate/status')
  return data
}

export async function createRun(payload: CreateRunPayload): Promise<{
  run_id: number
  task_id: number
  /** 云端档位没有 seed（每次随机），返回 null */
  seed: number | null
  batch_dir: string
  total: number
}> {
  const { data } = await apiClient.post('/generate/runs', payload)
  return data
}

export async function fetchRun(runId: number): Promise<GenerationRunDetail> {
  const { data } = await apiClient.get<GenerationRunDetail>(`/generate/runs/${runId}`)
  return data
}

export async function confirmImport(
  runId: number,
  filenames: string[],
  pornographicFilenames: string[] = [],
): Promise<{ imported: number; skipped: number; ids: string[] }> {
  const body: { filenames: string[]; pornographic_filenames?: string[] } = { filenames }
  if (pornographicFilenames.length > 0) {
    body.pornographic_filenames = pornographicFilenames
  }
  const { data } = await apiClient.post(`/generate/runs/${runId}/confirm`, body)
  return data
}

export async function cancelRun(runId: number): Promise<void> {
  await apiClient.post(`/generate/runs/${runId}/cancel`)
}

export async function discardRun(runId: number): Promise<{ removed_files: number }> {
  const { data } = await apiClient.delete(`/generate/runs/${runId}`)
  return data
}

export async function previewPrompt(inspirationIds: string[]): Promise<PromptPreview> {
  const { data } = await apiClient.post<PromptPreview>('/generate/prompt/preview', {
    inspiration_ids: inspirationIds,
  })
  return data
}

/** 调用本地 Qwen4 视觉模型识别参考图，返回图生图中文描述。 */
export async function analyzeReferencePrompt(
  inspirationIds: string[],
): Promise<VisionPromptPreview> {
  const { data } = await apiClient.post<VisionPromptPreview>('/generate/prompt/vision', {
    inspiration_ids: inspirationIds,
  })
  return data
}

/**
 * 生成历史（服务端分页 + 筛选）。
 *
 * 兼容两种调法：`listRuns(20)`（老代码）与 `listRuns({ page, size, q })`（新历史区）。
 * 后端同时接受 `limit`（旧）与 `size`（新），语义等价。
 */
export async function listRuns(
  query: number | GenerationHistoryQuery = 20,
): Promise<GenerationHistoryPage> {
  const params: GenerationHistoryQuery = typeof query === 'number' ? { limit: query } : query
  const { data } = await apiClient.get<GenerationHistoryPage>('/generate/runs', { params })
  return data
}

/**
 * 候选图地址：`width>0` 走服务端缩略图（首次生成后缓存在批次 `.thumbs/`），
 * `width` 缺省返回原图。悬停放大用 1024、入库弹窗卡片用 384。
 */
export function candidateUrl(runId: number, filename: string, width?: number): string {
  const base = `/api/generate/runs/${runId}/candidates/${encodeURIComponent(filename)}`
  return width ? `${base}?w=${width}` : base
}

/** 同参数再生成（seed=0 随机；>0 复现）。 */
/** 更新批次标注（收藏 / 命名 / 备注），返回更新后的批次摘要 */
export async function updateRunMeta(
  runId: number,
  patch: GenerationRunMetaPatch,
): Promise<GenerationRunBrief> {
  const { data } = await apiClient.patch<GenerationRunBrief>(`/generate/runs/${runId}`, patch)
  return data
}

/** 让本地模型给这批起个短标题（只返回建议，不写库；模型不可用时后端回退截断） */
export async function autoTitleRun(
  runId: number,
): Promise<{ title: string; source: 'ai' | 'fallback' }> {
  const { data } = await apiClient.post<{ title: string; source: 'ai' | 'fallback' }>(
    `/generate/runs/${runId}/auto-title`,
  )
  return data
}

/** 近 N 天出图统计（days=0 表示全部历史） */
export async function fetchRunStats(days = 30): Promise<GenerationRunStats> {
  const { data } = await apiClient.get<GenerationRunStats>('/generate/runs/stats', {
    params: { days },
  })
  return data
}

export async function retryRun(
  runId: number,
  seed = 0,
): Promise<{ run_id: number; task_id: number; seed: number | null }> {
  const { data } = await apiClient.post(`/generate/runs/${runId}/retry`, null, {
    params: { seed },
  })
  return data
}

/** 单张换 seed 重出（新建只含 1 张的批次，不动原批次）。 */
export async function regenerateCandidate(
  runId: number,
  filename: string,
  seed = 0,
  /** 多姿态合并视图重出时传当前组 group_id：新批次继续归入同一历史组（旧单批次不传） */
  groupId?: string,
): Promise<{
  run_id: number
  task_id: number
  seed: number | null
  original_seed: number
}> {
  const { data } = await apiClient.post(`/generate/runs/${runId}/regenerate`, null, {
    // group_id 为空时不带该 query（旧数据/单批次保持旧行为，不伪造分组）
    params: { filename, seed, ...(groupId ? { group_id: groupId } : {}) },
  })
  return data
}
