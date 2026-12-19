/** 出图参数面板的纯函数：数量归一、云端价格摘要、姿势提示词拼装与 ID 拆分。 */

import type { PoseItem } from '@/api/poseGallery'

export function normalizeCount(value: number | undefined | null): number {
  return Math.min(4, Math.max(1, Math.round(Number(value) || 1)))
}

export function normalizeSteps(value: number | undefined | null): number {
  return Math.min(30, Math.max(1, Math.round(Number(value) || 1)))
}

/** 档位卡片上的价格摘要：区分输入图与输出图。 */
export function modelPricingText(m: {
  provider?: string
  costPerImage: number
  costPerInputImage: number
  freeInputImages: number
  outputPriceTiers: unknown[]
}): string {
  if (m.provider !== 'ark') return ''
  const tierPrices = m.outputPriceTiers
    .map((tier) => (tier as { price_cny?: unknown } | null)?.price_cny)
    .filter((price): price is number => typeof price === 'number' && price > 0)
  const minOutput = tierPrices.length ? Math.min(...tierPrices) : m.costPerImage
  const output =
    minOutput > 0
      ? `输出 ¥${minOutput.toFixed(2)}/张${m.outputPriceTiers.length > 1 ? '起' : ''}`
      : ''
  const input =
    m.costPerInputImage > 0
      ? m.freeInputImages > 0
        ? `输入首${m.freeInputImages}张免费，超出 ¥${m.costPerInputImage.toFixed(2)}/张`
        : `输入 ¥${m.costPerInputImage.toFixed(2)}/张`
      : '输入免费'
  return [output, input].filter(Boolean).join(' · ')
}

/** 去掉上一次自动插入的姿势提示，保留用户手写部分。 */
export function stripAutoPrompt(current: string, lastAutoPrompt: string): string {
  let base = current
  if (lastAutoPrompt && base.includes(lastAutoPrompt)) {
    base = base.replace(lastAutoPrompt, '')
  }
  base = base
    .split('\n')
    .filter(
      (line) =>
        !/^(保持(?:第 ?1 ?|前 \d+ )张参考图|人物姿势：|按最后一张参考图的姿势)/.test(line.trim()),
    )
    .join('\n')
  return base.trim()
}

/** 姿势体系的构图词：上半身不要硬写「全身照」，双人不要写成单人构图。 */
function poseFraming(system: string): string {
  if (system.includes('上半身')) return '上半身构图（半身照）'
  if (system.includes('双人')) return '双人合照'
  return '全身照'
}

/** 文生图的姿势描述：不引用参考图，直接写人物姿势。 */
export function buildPoseTextPrompt(pose: PoseItem): string {
  return `人物姿势：${pose.name}（${pose.angle}），${poseFraming(pose.system)}。`
}

/** 生成一段「换姿势」描述（手动插入与一键出图共用）。 */
export function buildPosePrompt(pose: PoseItem, refCount: number): string {
  const subject = refCount > 1 ? `前 ${refCount} 张参考图` : '第 1 张参考图'
  return `保持${subject}中的人物长相、发型与服装不变，按最后一张参考图的姿势（${pose.name}·${pose.angle}）重新生成，${poseFraming(pose.system)}。`
}

/** 把「逗号/中文逗号/空白」分隔的 id 串拆成数组。 */
export function splitIds(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  ]
}
