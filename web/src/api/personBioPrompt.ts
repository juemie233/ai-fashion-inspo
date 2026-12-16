/** 人物简介生成模板（全局 Prompt）API：人物管理页头「AI 简介模板」弹窗使用。
 *
 * 后端接口保持 `/ai/person-bio-prompt` 不变：GET 读取当前与默认模板，
 * PUT 保存自定义模板，DELETE 删除自定义模板并回退默认。
 * 中文错误提示由调用方（弹窗）经 `getApiErrorMessage` 统一处理。
 */

import apiClient from './client'

/** GET /ai/person-bio-prompt 的响应：当前模板、默认模板、字数与是否默认。 */
interface PersonBioPromptData {
  prompt: string
  /** 默认模板（用于展示与判断当前是否为默认） */
  default: string
  length: number
  /** 当前保存的模板是否等于默认模板（是则前端禁用「恢复默认」） */
  is_default: boolean
}

/** PUT /ai/person-bio-prompt 的响应。 */
interface PersonBioPromptUpdateResult {
  message?: string
  length?: number
}

/** DELETE /ai/person-bio-prompt 的响应（回退默认模板）。 */
interface PersonBioPromptResetResult {
  message?: string
  prompt?: string
  length?: number
}

/** 读取当前人物简介生成模板、默认模板及是否默认。 */
export async function fetchPersonBioPrompt(): Promise<PersonBioPromptData> {
  const { data } = await apiClient.get<PersonBioPromptData>('/ai/person-bio-prompt')
  return data
}

/** 保存人物简介生成模板（全局共用；空模板由弹窗与后端双重校验）。 */
export async function updatePersonBioPrompt(prompt: string): Promise<PersonBioPromptUpdateResult> {
  const { data } = await apiClient.put<PersonBioPromptUpdateResult>('/ai/person-bio-prompt', {
    prompt,
  })
  return data
}

/** 恢复默认人物简介生成模板（删除自定义模板；幂等）。 */
export async function resetPersonBioPrompt(): Promise<PersonBioPromptResetResult> {
  const { data } = await apiClient.delete<PersonBioPromptResetResult>('/ai/person-bio-prompt')
  return data
}
