/**
 * 分析配置与调优工作台 API 层（2026-12-15「参数调优重构」第一批）。
 *
 * 只负责请求与响应类型收口，组件负责表单状态与中文提示：
 * - 分析配置：全局默认（只读）+ 模型覆盖（单请求原子保存）；
 * - 全局提示词库 CRUD、模型当前提示词绑定/恢复系统默认；
 * - 模型配置总览、清除参数/Prompt 覆盖、跨模型复制。
 *
 * 人物简介 Prompt 与「重置所有数据」已迁出到各自域的 API 模块，本文件不再提供。
 */

import apiClient from '@/api/client'

/** 七个可调参数键（与后端 CONFIG_FIELDS 顺序/命名一致） */
export type AiConfigField =
  'timeout' | 'temperature' | 'top_p' | 'top_k' | 'num_predict' | 'num_ctx' | 'think'

/** 分析参数集合：全局默认、模型生效值、覆盖项共用同一结构 */
export interface AiConfigValues {
  timeout: number
  temperature: number
  top_p: number
  top_k: number
  num_predict: number
  num_ctx: number
  think: boolean
}

/** 模型覆盖项：只包含实际写入 model_configs.json 的键（仅本模块与组件 props 内部使用） */
type AiConfigOverrides = Partial<AiConfigValues>

/** GET /api/ai/config?model=：生效值 = 全局默认 + 模型覆盖 */
export interface AiConfigData {
  active_model: string
  model: string
  ollama_base_url: string
  defaults: AiConfigValues
  values: AiConfigValues
  overrides: AiConfigOverrides
}

/** 模型总览中的单个可用模型 */
export interface ModelConfigOverviewItem {
  name: string
  is_active: boolean
  installed: boolean
  has_config: boolean
  config_fields: string[]
  overrides: AiConfigOverrides
  has_prompt: boolean
  prompt_length: number
}

/** GET /api/ai/model-config/overview */
export interface ModelConfigOverview {
  ollama_connected: boolean
  defaults: AiConfigValues
  models: ModelConfigOverviewItem[]
}

/** GET /api/ai/prompt?model=：Prompt 正文、是否自定义与内容版本 hash */
export interface PromptData {
  prompt: string
  /** 只读系统默认 Prompt 正文（用于提示词库新建时的参考/复制） */
  default_prompt: string
  length: number
  model: string
  is_custom: boolean
  prompt_version: string
  default_prompt_version: string
  prompt_id: number | null
  prompt_name: string | null
}

/** 全局命名提示词模板 */
export interface PromptLibraryItem {
  id: number
  name: string
  note: string
  content: string
  content_hash: string
  created_at: string
  updated_at: string
  used_by_models: string[]
}

/** GET /api/ai/prompts 响应 */
interface PromptListResult {
  items: PromptLibraryItem[]
  total: number
}

/** 新建/更新提示词请求体 */
interface PromptCreateInput {
  name: string
  note?: string
  content: string
}

interface PromptUpdateInput {
  name?: string
  note?: string
  content?: string
}

/** PUT /api/ai/config 请求体：model 明确目标模型，其余字段提交当前表单值 */
export interface SaveConfigInput extends AiConfigValues {
  model: string
}

/** 模型配置页变更事件（子页 → 容器）：通知容器刷新对应数据 */
export interface ModelConfigChangePayload {
  model: string
  /** config=清除参数覆盖；prompt=清除 Prompt 覆盖；copy=跨模型复制（model 为目标模型） */
  kind: 'config' | 'prompt' | 'copy'
}

/** POST /api/ai/model-config/copy 响应 */
export interface ModelConfigCopyResult {
  message: string
  source: string
  destination: string
  copied_config: boolean
  copied_prompt: boolean
}

// ===== 以下响应类型仅本模块内部使用（组件按返回值推断即可） =====

interface ConfigSaveResult {
  message: string
  model: string
  values: AiConfigValues
  overrides: AiConfigOverrides
  defaults: AiConfigValues
}

interface ModelConfigClearResult {
  message: string
  model: string
  values: AiConfigValues
  overrides: AiConfigOverrides
}

interface PromptBindResult extends PromptData {
  message: string
}

interface PromptDeleteResult {
  message: string
  prompt_id: number
}

export function useAiSettingsApi() {
  return {
    // ===== 模型配置总览 / 清除 / 复制 =====

    /** 全部可用模型 + 全局默认 + Ollama 连接状态 */
    fetchModelConfigOverview: async () => {
      const { data } = await apiClient.get<ModelConfigOverview>('/ai/model-config/overview')
      return data
    },

    /** 清除指定模型的参数覆盖（不影响 Prompt）；无覆盖时幂等成功 */
    clearModelConfig: async (model: string) => {
      const { data } = await apiClient.delete<ModelConfigClearResult>('/ai/model-config', {
        params: { model },
      })
      return data
    },

    /** 把源模型的参数覆盖与 Prompt 覆盖复制到目标模型（整份覆盖目标） */
    copyModelConfig: async (source: string, destination: string) => {
      const { data } = await apiClient.post<ModelConfigCopyResult>('/ai/model-config/copy', {
        source,
        destination,
      })
      return data
    },

    // ===== 分析参数（全局默认 + 模型覆盖） =====

    /** 读取指定模型的生效值、全局默认与覆盖项；不传 model 时后端回退当前激活模型 */
    fetchConfig: async (model?: string) => {
      const { data } = await apiClient.get<AiConfigData>('/ai/config', {
        params: model ? { model } : undefined,
      })
      return data
    },

    /** 单请求原子保存该模型参数；与默认相等的字段由后端自动剔除覆盖 */
    saveConfig: async (payload: SaveConfigInput) => {
      const { data } = await apiClient.put<ConfigSaveResult>('/ai/config', payload)
      return data
    },

    // ===== 按模型 Prompt =====

    /** 读取指定模型的生效 Prompt（自定义或继承默认）与版本 hash */
    fetchPrompt: async (model?: string) => {
      const { data } = await apiClient.get<PromptData>('/ai/prompt', {
        params: model ? { model } : undefined,
      })
      return data
    },

    /** 全局提示词库列表（含正文与当前绑定模型） */
    fetchPrompts: async () => {
      const { data } = await apiClient.get<PromptListResult>('/ai/prompts')
      return data
    },

    /** 新建命名提示词 */
    createPrompt: async (payload: PromptCreateInput) => {
      const { data } = await apiClient.post<PromptLibraryItem>('/ai/prompts', payload)
      return data
    },

    /** 更新命名提示词的名称/备注/正文 */
    updatePrompt: async (promptId: number, payload: PromptUpdateInput) => {
      const { data } = await apiClient.put<PromptLibraryItem>(`/ai/prompts/${promptId}`, payload)
      return data
    },

    /** 复制提示词为新模板 */
    copyPrompt: async (promptId: number, name?: string) => {
      const { data } = await apiClient.post<PromptLibraryItem>(`/ai/prompts/${promptId}/copy`, {
        name: name ?? null,
      })
      return data
    },

    /** 删除未被模型绑定的提示词（隐藏历史快照保留） */
    deletePrompt: async (promptId: number) => {
      const { data } = await apiClient.delete<PromptDeleteResult>(`/ai/prompts/${promptId}`)
      return data
    },

    /** 绑定模型当前提示词；promptId=null 表示回退系统默认 */
    bindPrompt: async (model: string, promptId: number | null) => {
      const { data } = await apiClient.put<PromptBindResult>(
        '/ai/prompt',
        { prompt_id: promptId },
        { params: { model } },
      )
      return data
    },

    /** 解除模型当前提示词绑定，回退系统默认（幂等） */
    resetPrompt: async (model: string) => {
      const { data } = await apiClient.delete<PromptBindResult>('/ai/prompt', {
        params: { model },
      })
      return data
    },
  }
}
