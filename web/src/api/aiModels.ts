/** AI 模型与提示词选项（组合分析等页面使用）。 */

import apiClient from './client'

/** 已安装模型列表。 */
export async function fetchAiModels<T = unknown>(): Promise<T> {
  const { data } = await apiClient.get<T>('/ai/models')
  return data
}

/** 可用提示词选项。 */
export async function fetchPromptOptions<T = unknown>(): Promise<T> {
  const { data } = await apiClient.get<T>('/ai/prompt-options')
  return data
}
