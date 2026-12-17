/** 云端出图费用估算（与后端 `estimate_ark_cost` 同一口径）。
 *
 * 单次请求（一个姿态 = 一次请求）：
 *   输入图（素材图 + 姿态图）× 输入图单价（部分模型首张免费）
 *   + 输出图 1 张 × 输出图单价（按实际像素档位）
 * 多姿态会发多次请求，输入图费用按次重复；实际以火山方舟账单为准。
 */

import type { CloudOutputPriceTier } from '@/api/generate'

export interface CloudPricingModel {
  costPerImage: number
  costPerInputImage: number
  freeInputImages: number
  outputPriceTiers: CloudOutputPriceTier[]
}

interface CloudCostEstimate {
  inputImages: number
  billableInputImages: number
  freeInputImages: number
  inputUnitPrice: number
  inputCost: number
  outputUnitPrice: number
  outputCost: number
  requestCost: number
  requests: number
  totalCost: number
}

/** 按所选输出尺寸取输出图单价；没有像素档位时回退到模型的默认输出单价。 */
export function cloudOutputPrice(model: CloudPricingModel, size: string): number {
  const tiers = [...(model.outputPriceTiers ?? [])]
    .filter((tier) => tier.max_pixels > 0 && tier.price_cny > 0)
    .sort((a, b) => a.max_pixels - b.max_pixels)
  if (!tiers.length) return model.costPerImage

  const match = /^(\d+)\s*x\s*(\d+)$/i.exec(String(size || '').trim())
  if (!match) return model.costPerImage
  const pixels = Number(match[1]) * Number(match[2])
  const hit = tiers.find((tier) => pixels <= tier.max_pixels) ?? tiers[tiers.length - 1]
  return hit?.price_cny ?? model.costPerImage
}

export function estimateCloudCost(
  model: CloudPricingModel | null,
  options: { inputImages: number; size: string; requests: number },
): CloudCostEstimate | null {
  if (!model) return null
  const outputUnitPrice = cloudOutputPrice(model, options.size)
  if (!Number.isFinite(outputUnitPrice) || outputUnitPrice <= 0) return null

  const inputImages = Math.max(0, Math.floor(options.inputImages))
  const freeInputImages = Math.max(0, Math.floor(model.freeInputImages || 0))
  const inputUnitPrice = Math.max(0, model.costPerInputImage || 0)
  const billableInputImages = inputUnitPrice > 0 ? Math.max(0, inputImages - freeInputImages) : 0
  const round4 = (value: number): number => Math.round(value * 10000) / 10000
  const inputCost = round4(billableInputImages * inputUnitPrice)
  const outputCost = round4(outputUnitPrice)
  const requestCost = round4(inputCost + outputCost)
  const requests = Math.max(1, Math.floor(options.requests || 1))
  return {
    inputImages,
    billableInputImages,
    freeInputImages,
    inputUnitPrice,
    inputCost,
    outputUnitPrice,
    outputCost,
    requestCost,
    requests,
    totalCost: round4(requestCost * requests),
  }
}
