/** 移入垃圾桶的删除原因选项（与 Web 端 TrashReasonModal 完全一致：6 项 + 说明文案）。
 *
 * 原因随素材进入垃圾桶（trash_reason），供垃圾桶筛选与负样本学习归因；
 * `AI生成` 在这里也可手动选（与 Web 端同选项），不是只有系统自动清理才能用。
 */

import type { TrashReason } from '../services/api'

export interface TrashReasonOption {
  value: TrashReason
  /** 选项主文案（与 Web 端 label 一致） */
  label: string
  /** 说明文案（与 Web 端 desc 一致） */
  desc: string
  /** testID 后缀（中文值不适合直接当 testID） */
  key: string
}

export const TRASH_REASON_OPTIONS: TrashReasonOption[] = [
  { value: '质量差', label: '质量差', desc: '模糊、截断、构图不佳', key: 'quality' },
  { value: '重复', label: '重复', desc: '与其他素材内容重复', key: 'duplicate' },
  { value: '不喜欢', label: '不喜欢', desc: '内容无参考价值', key: 'dislike' },
  { value: '隐私', label: '隐私', desc: '包含隐私信息', key: 'privacy' },
  { value: 'AI生成', label: 'AI 生成', desc: '疑似 AI 生成内容', key: 'ai' },
  { value: '其他', label: '其他', desc: '其他原因', key: 'other' },
]
