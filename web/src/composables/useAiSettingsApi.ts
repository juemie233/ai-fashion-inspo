/**
 * 分析配置与调优工作台 API 层（2026-12-15「参数调优重构」第一批）。
 *
 * 只负责请求与响应类型收口，组件负责表单状态与中文提示：
 * - 分析配置：全局默认（只读）+ 模型覆盖（单请求原子保存）；
 * - 按模型读取/保存/恢复默认 Prompt 与 Prompt 版本历史；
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
  length: number
  model: string
  is_custom: boolean
  prompt_version: string
  default_prompt_version: string
}

/** Prompt 版本记录（第一批保持旧结构：正文 / 保存时间 / 字符数） */
export interface PromptVersion {
  prompt: string
  saved_at: string
  length: number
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

interface PromptSaveResult {
  message: string
  model: string
  is_custom: boolean
  prompt_version: string
}

interface PromptResetResult {
  message: string
  model: string
  prompt: string
  is_custom: boolean
  prompt_version: string
}

interface PromptVersionsResult {
  versions: PromptVersion[]
  current: string
  model: string
  current_prompt_version: string
}

interface PromptVersionSaveResult {
  message: string
  total_versions: number
  model: string
}

interface PromptRollbackResult {
  message: string
  prompt: string
  model: string
  current_prompt_version: string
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

    /** 保存指定模型的自定义 Prompt（query 带 model，body 为 prompt 原文） */
    savePrompt: async (model: string, prompt: string) => {
      const { data } = await apiClient.put<PromptSaveResult>(
        '/ai/prompt',
        { prompt },
        { params: { model } },
      )
      return data
    },

    /** 删除指定模型的自定义 Prompt，回退默认 Prompt（幂等） */
    resetPrompt: async (model: string) => {
      const { data } = await apiClient.delete<PromptResetResult>('/ai/prompt', {
        params: { model },
      })
      return data
    },

    /** 指定模型的 Prompt 版本历史（最新在前） */
    fetchPromptVersions: async (model: string) => {
      const { data } = await apiClient.get<PromptVersionsResult>('/ai/prompt/versions', {
        params: { model },
      })
      return data
    },

    /** 把指定模型当前生效的 Prompt 保存为一个版本 */
    savePromptVersion: async (model: string) => {
      const { data } = await apiClient.post<PromptVersionSaveResult>(
        '/ai/prompt/save-version',
        null,
        { params: { model } },
      )
      return data
    },

    /** 回滚指定模型 Prompt 到版本（index 0 = 最新版本，保持旧语义） */
    rollbackPrompt: async (index: number, model: string) => {
      const { data } = await apiClient.post<PromptRollbackResult>('/ai/prompt/rollback', {
        index,
        model,
      })
      return data
    },
  }
}
