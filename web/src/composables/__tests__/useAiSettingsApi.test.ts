/**
 * 分析配置与调优工作台 API 层（useAiSettingsApi）测试。
 *
 * 2026-12-15「参数调优重构」第一批契约：旧 /ai/settings、/ai/sampling-params、人物简介
 * Prompt 与 /ai/reset 均已移出本模块；这里逐条锁死新端点的路径、query/body 与解包行为，
 * 契约错一处设置页就会 404/422，且页面级测试无法覆盖每个请求细节。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: {
    get: mocks.get,
    post: mocks.post,
    put: mocks.put,
    delete: mocks.delete,
  },
}))

import { useAiSettingsApi } from '../useAiSettingsApi'

function lastArgs(mockFn: { mock: { calls: unknown[][] } }): unknown[] {
  return mockFn.mock.calls.at(-1) ?? []
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue({ data: {} })
  mocks.post.mockResolvedValue({ data: {} })
  mocks.put.mockResolvedValue({ data: {} })
  mocks.delete.mockResolvedValue({ data: {} })
})

describe('分析配置：GET/PUT /ai/config', () => {
  const configData = {
    active_model: 'qwen3-vl:8b-instruct-q4_K_M',
    model: 'qwen3-vl:8b-instruct',
    ollama_base_url: 'http://127.0.0.1:11434',
    defaults: {
      timeout: 300,
      temperature: 0.7,
      top_p: 0.9,
      top_k: 40,
      num_predict: 4096,
      num_ctx: 16384,
      think: false,
    },
    values: {
      timeout: 180,
      temperature: 0.7,
      top_p: 0.9,
      top_k: 40,
      num_predict: 2048,
      num_ctx: 16384,
      think: false,
    },
    overrides: { timeout: 180, num_predict: 2048 },
  }

  it('读取指定模型：query 带 model 并解包 data', async () => {
    const api = useAiSettingsApi()
    mocks.get.mockResolvedValueOnce({ data: configData })

    await expect(api.fetchConfig('qwen3-vl:8b-instruct')).resolves.toBe(configData)
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/config', {
      params: { model: 'qwen3-vl:8b-instruct' },
    })
  })

  it('不传 model 时不带 query（后端回退当前激活模型）', async () => {
    const api = useAiSettingsApi()
    mocks.get.mockResolvedValueOnce({ data: configData })

    await api.fetchConfig()
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/config', { params: undefined })
  })

  it('保存：PUT /ai/config 单请求携带 model + 七个参数（body，不拼 query）', async () => {
    const api = useAiSettingsApi()
    const payload = {
      model: 'qwen3-vl:8b-instruct',
      timeout: 180,
      temperature: 0.6,
      top_p: 0.85,
      top_k: 30,
      num_predict: 2048,
      num_ctx: 8192,
      think: true,
    }
    const saved = {
      message: '模型参数已保存',
      model: payload.model,
      values: {
        timeout: 180,
        temperature: 0.6,
        top_p: 0.85,
        top_k: 30,
        num_predict: 2048,
        num_ctx: 8192,
        think: true,
      },
      overrides: {
        timeout: 180,
        temperature: 0.6,
        top_p: 0.85,
        top_k: 30,
        num_predict: 2048,
        num_ctx: 8192,
        think: true,
      },
      defaults: configData.defaults,
    }
    mocks.put.mockResolvedValueOnce({ data: saved })

    await expect(api.saveConfig(payload)).resolves.toBe(saved)
    // 单请求：参数全部在 body，第三参不存在（不会走 query）
    await expect(mocks.put).toHaveBeenLastCalledWith('/ai/config', payload)
  })
})

describe('模型配置总览 / 清除 / 复制', () => {
  it('总览：GET /ai/model-config/overview', async () => {
    const api = useAiSettingsApi()
    const overview = {
      ollama_connected: true,
      defaults: {
        timeout: 300,
        temperature: 0.7,
        top_p: 0.9,
        top_k: 40,
        num_predict: 4096,
        num_ctx: 16384,
        think: false,
      },
      models: [
        {
          name: 'qwen3-vl:8b-instruct',
          is_active: true,
          installed: true,
          has_config: true,
          config_fields: ['timeout'],
          overrides: { timeout: 180 },
          has_prompt: false,
          prompt_length: 0,
        },
      ],
    }
    mocks.get.mockResolvedValueOnce({ data: overview })

    await expect(api.fetchModelConfigOverview()).resolves.toBe(overview)
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/model-config/overview')
  })

  it('清除参数覆盖：DELETE /ai/model-config?model=（只删参数，不影响 Prompt）', async () => {
    const api = useAiSettingsApi()
    const result = {
      message: "已清除模型 'qwen3-vl:8b-instruct' 的参数覆盖",
      model: 'qwen3-vl:8b-instruct',
      values: { timeout: 300 },
      overrides: {},
    }
    mocks.delete.mockResolvedValueOnce({ data: result })

    await expect(api.clearModelConfig('qwen3-vl:8b-instruct')).resolves.toBe(result)
    expect(mocks.delete).toHaveBeenLastCalledWith('/ai/model-config', {
      params: { model: 'qwen3-vl:8b-instruct' },
    })
  })

  it('复制：POST /ai/model-config/copy，body 带 source + destination 并返回 copied_*', async () => {
    const api = useAiSettingsApi()
    const result = {
      message: "已将 'a' 的参数覆盖复制到 'b'",
      source: 'a',
      destination: 'b',
      copied_config: true,
      copied_prompt: false,
    }
    mocks.post.mockResolvedValueOnce({ data: result })

    await expect(api.copyModelConfig('a', 'b')).resolves.toBe(result)
    expect(mocks.post).toHaveBeenLastCalledWith('/ai/model-config/copy', {
      source: 'a',
      destination: 'b',
    })
  })
})

describe('按模型 Prompt', () => {
  const promptData = {
    prompt: '当前模型的分析 Prompt',
    length: 11,
    model: 'qwen3-vl:8b-instruct',
    is_custom: true,
    prompt_version: 'a1b2c3d4',
    default_prompt_version: 'deadbeef',
  }

  it('读取：GET /ai/prompt?model=；不传 model 时 query 为 undefined', async () => {
    const api = useAiSettingsApi()
    mocks.get.mockResolvedValueOnce({ data: promptData })

    await expect(api.fetchPrompt('qwen3-vl:8b-instruct')).resolves.toBe(promptData)
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/prompt', {
      params: { model: 'qwen3-vl:8b-instruct' },
    })

    mocks.get.mockResolvedValueOnce({ data: promptData })
    await api.fetchPrompt()
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/prompt', { params: undefined })
  })

  it('保存：PUT /ai/prompt?model=，body 为 prompt 原文', async () => {
    const api = useAiSettingsApi()
    const saved = {
      message: 'Prompt 已更新',
      model: 'qwen3-vl:8b-instruct',
      is_custom: true,
      prompt_version: 'a1b2c3d4',
    }
    mocks.put.mockResolvedValueOnce({ data: saved })

    await expect(api.savePrompt('qwen3-vl:8b-instruct', '新的 Prompt')).resolves.toBe(saved)
    expect(mocks.put).toHaveBeenLastCalledWith(
      '/ai/prompt',
      { prompt: '新的 Prompt' },
      { params: { model: 'qwen3-vl:8b-instruct' } },
    )
  })

  it('恢复默认：DELETE /ai/prompt?model=，返回默认 Prompt 与 is_custom=false', async () => {
    const api = useAiSettingsApi()
    const reset = {
      message: '已恢复默认 Prompt',
      model: 'qwen3-vl:8b-instruct',
      prompt: '默认 Prompt',
      is_custom: false,
      prompt_version: 'deadbeef',
    }
    mocks.delete.mockResolvedValueOnce({ data: reset })

    await expect(api.resetPrompt('qwen3-vl:8b-instruct')).resolves.toBe(reset)
    expect(mocks.delete).toHaveBeenLastCalledWith('/ai/prompt', {
      params: { model: 'qwen3-vl:8b-instruct' },
    })
  })
})

describe('Prompt 版本历史（按模型）', () => {
  const versionsData = {
    versions: [{ prompt: '旧 Prompt', saved_at: '2026-12-15T10:00:00', length: 8 }],
    current: '当前...',
    model: 'qwen3-vl:8b-instruct',
    current_prompt_version: 'a1b2c3d4',
  }

  it('版本列表 / 保存版本 / 回滚均带所选模型', async () => {
    const api = useAiSettingsApi()

    mocks.get.mockResolvedValueOnce({ data: versionsData })
    await expect(api.fetchPromptVersions('qwen3-vl:8b-instruct')).resolves.toBe(versionsData)
    expect(mocks.get).toHaveBeenLastCalledWith('/ai/prompt/versions', {
      params: { model: 'qwen3-vl:8b-instruct' },
    })

    mocks.post.mockResolvedValueOnce({
      data: { message: '已保存版本 #1', total_versions: 1, model: 'qwen3-vl:8b-instruct' },
    })
    await api.savePromptVersion('qwen3-vl:8b-instruct')
    expect(lastArgs(mocks.post)).toEqual([
      '/ai/prompt/save-version',
      null,
      { params: { model: 'qwen3-vl:8b-instruct' } },
    ])

    mocks.post.mockResolvedValueOnce({
      data: {
        message: '已回滚到版本 #1',
        prompt: '旧 Prompt',
        model: 'qwen3-vl:8b-instruct',
        current_prompt_version: 'deadbeef',
      },
    })
    await api.rollbackPrompt(2, 'qwen3-vl:8b-instruct')
    expect(mocks.post).toHaveBeenLastCalledWith('/ai/prompt/rollback', {
      index: 2,
      model: 'qwen3-vl:8b-instruct',
    })
  })
})

describe('迁出与移除的旧接口', () => {
  it('不再提供旧 settings/sampling、重置数据与人物简介 Prompt 函数', () => {
    const api = useAiSettingsApi()
    for (const removed of [
      'fetchSettings',
      'saveSettings',
      'fetchSamplingParams',
      'saveSamplingParams',
      'resetAllData',
      'fetchBioPrompt',
      'updateBioPrompt',
      'resetBioPrompt',
      'fetchConfigOverview',
      'updatePrompt',
    ]) {
      expect(removed in api, `不应再暴露 ${removed}`).toBe(false)
    }
  })
})

describe('错误透传', () => {
  it('请求失败原样 reject（由组件负责中文提示）', async () => {
    mocks.get.mockRejectedValueOnce(new Error('config 500'))
    const api = useAiSettingsApi()

    await expect(api.fetchConfig('qwen3-vl:8b-instruct')).rejects.toThrow('config 500')
  })
})
