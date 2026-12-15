/**
 * WebSocket 客户端（`useWebSocket`）**补缺用例**：
 * `api_key` 鉴权参数拼接、构造失败重连、组件内自动退订、无 Pinia 降级与心跳/分发边界。
 *
 * 既有测试覆盖了建连、分发、退避重连与重连补偿。12-11 后新增了
 * 「WS 端点携带 api_key」（鉴权开启时浏览器 WebSocket 无法自定义请求头，只能走 query），
 * 本文件锁住它的拼接/编码规则，并补齐只在异常路径出现的分支。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'

const OPEN = 1
const CONNECTING = 0

const mocks = vi.hoisted(() => ({
  getApiKey: vi.fn(() => ''),
}))

vi.mock('@/api/client', () => ({
  getApiKey: mocks.getApiKey,
}))

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static OPEN = OPEN
  static CONNECTING = CONNECTING
  static throwNext = false

  url: string
  readyState = CONNECTING
  sent: string[] = []
  onopen: (() => void) | null = null
  onmessage: ((evt: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null

  constructor(url: string) {
    if (FakeWebSocket.throwNext) {
      FakeWebSocket.throwNext = false
      throw new Error('WebSocket 不可用')
    }
    this.url = url
    FakeWebSocket.instances.push(this)
  }

  send(data: string) {
    this.sent.push(data)
  }

  open() {
    this.readyState = OPEN
    this.onopen?.()
  }

  receive(data: unknown) {
    this.onmessage?.({ data })
  }

  close() {
    this.readyState = 3
    this.onclose?.()
  }
}

async function loadWs() {
  return import('../useWebSocket')
}

function defaultWsBase(): string {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws'
  return `${protocol}://${location.host}/ws`
}

describe('useWebSocket 补缺', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.stubEnv('MODE', 'development')
    vi.useFakeTimers()
    setActivePinia(createPinia())
    FakeWebSocket.instances = []
    FakeWebSocket.throwNext = false
    mocks.getApiKey.mockReturnValue('')
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  describe('WS URL 与 api_key', () => {
    it('未配置 api_key 且无 VITE_WS_URL：使用协议+host 推导的 /ws', async () => {
      const ws = await loadWs()
      ws.subscribeWs('task_event', () => {})

      expect(FakeWebSocket.instances).toHaveLength(1)
      expect(FakeWebSocket.instances[0].url).toBe(defaultWsBase())
      expect(FakeWebSocket.instances[0].url).not.toContain('api_key')
    })

    it('配置 api_key：拼为 ?api_key=... 并做 URL 编码', async () => {
      mocks.getApiKey.mockReturnValue('a b&c/中文')
      const ws = await loadWs()
      ws.connectTaskWebSocket()

      expect(FakeWebSocket.instances[0].url).toBe(
        `${defaultWsBase()}?api_key=${encodeURIComponent('a b&c/中文')}`,
      )
    })

    it('VITE_WS_URL 覆盖：无 query 用 ? 追加，已有 query 用 & 追加', async () => {
      vi.stubEnv('VITE_WS_URL', 'wss://ws.example.com/custom')
      mocks.getApiKey.mockReturnValue('k1')
      const ws = await loadWs()
      ws.connectTaskWebSocket()
      expect(FakeWebSocket.instances[0].url).toBe('wss://ws.example.com/custom?api_key=k1')

      // 重来一遍：覆盖地址自带 query 时不能拼出第二个 ?
      vi.resetModules()
      FakeWebSocket.instances = []
      vi.stubEnv('VITE_WS_URL', 'wss://ws.example.com/custom?token=1')
      mocks.getApiKey.mockReturnValue('k2')
      const ws2 = await loadWs()
      ws2.connectTaskWebSocket()
      expect(FakeWebSocket.instances[0].url).toBe('wss://ws.example.com/custom?token=1&api_key=k2')
    })

    it('VITE_WS_URL 覆盖且无 api_key：原样使用，不追加空参数', async () => {
      vi.stubEnv('VITE_WS_URL', 'ws://127.0.0.1:18888/ws')
      mocks.getApiKey.mockReturnValue('')
      const ws = await loadWs()
      ws.connectTaskWebSocket()

      expect(FakeWebSocket.instances[0].url).toBe('ws://127.0.0.1:18888/ws')
    })
  })

  describe('建连异常与降级', () => {
    it('WebSocket 构造函数抛错：走重连调度，1s 后重新建连', async () => {
      FakeWebSocket.throwNext = true
      const ws = await loadWs()

      ws.connectTaskWebSocket()
      expect(FakeWebSocket.instances).toHaveLength(0)

      await vi.advanceTimersByTimeAsync(1000)
      expect(FakeWebSocket.instances).toHaveLength(1)
    })

    it('CONNECTING 状态下重复 connectTaskWebSocket 不新建连接', async () => {
      const ws = await loadWs()
      ws.connectTaskWebSocket()
      ws.connectTaskWebSocket()
      ws.subscribeWs('task_event', () => {})
      expect(FakeWebSocket.instances).toHaveLength(1)
    })

    it('无活动 Pinia：isWsConnected 安全返回 false，建连/断开不抛错', async () => {
      const ws = await loadWs()
      setActivePinia(undefined as never)

      expect(ws.isWsConnected()).toBe(false)
      ws.subscribeWs('task_event', () => {})
      const socket = FakeWebSocket.instances[0]
      expect(() => socket.open()).not.toThrow()
      expect(ws.isWsConnected()).toBe(false)
      expect(() => socket.close()).not.toThrow()
      expect(ws.isWsConnected()).toBe(false)
    })

    it('连接状态写入 ui store（open → true，close → false）', async () => {
      const ws = await loadWs()
      ws.connectTaskWebSocket()
      const socket = FakeWebSocket.instances[0]
      socket.open()
      expect(ws.isWsConnected()).toBe(true)
      socket.close()
      expect(ws.isWsConnected()).toBe(false)
    })
  })

  describe('组件内订阅的自动清理', () => {
    it('组件卸载自动注销事件订阅与重连补偿订阅', async () => {
      const ws = await loadWs()
      const handler = vi.fn()
      const onReconnect = vi.fn()
      const Comp = defineComponent({
        setup() {
          ws.subscribeWs('task_event', handler)
          ws.onWsReconnected(onReconnect)
          return () => h('div', 'ws')
        },
      })

      const wrapper = mount(Comp)
      const socket = FakeWebSocket.instances[0]
      socket.open()
      socket.receive(JSON.stringify({ type: 'task_event', n: 1 }))
      expect(handler).toHaveBeenCalledTimes(1)

      wrapper.unmount()
      socket.receive(JSON.stringify({ type: 'task_event', n: 2 }))
      expect(handler).toHaveBeenCalledTimes(1)

      // 重连补偿 handler 也已随卸载注销
      socket.close()
      await vi.advanceTimersByTimeAsync(1000)
      FakeWebSocket.instances[1].open()
      expect(onReconnect).not.toHaveBeenCalled()
    })
  })

  describe('心跳与消息分发边界', () => {
    it('心跳只在连接处于 OPEN 时发送（非 OPEN 不误发）', async () => {
      const ws = await loadWs()
      ws.subscribeWs('task_event', () => {})
      const socket = FakeWebSocket.instances[0]
      socket.open()

      // 连接进入关闭态但尚未触发 onclose 的窗口：心跳不应继续发
      socket.readyState = 3
      await vi.advanceTimersByTimeAsync(25_000)
      expect(socket.sent).not.toContain('ping')

      socket.readyState = OPEN
      await vi.advanceTimersByTimeAsync(25_000)
      expect(socket.sent).toContain('ping')
    })

    it('非字符串 data、JSON null、无 type 对象都静默忽略', async () => {
      const ws = await loadWs()
      const handler = vi.fn()
      ws.subscribeWs('task_event', handler)
      const socket = FakeWebSocket.instances[0]
      socket.open()

      socket.receive(new Uint8Array([1, 2, 3]))
      socket.receive(JSON.stringify(null))
      socket.receive(JSON.stringify(123))
      socket.receive(JSON.stringify({ type: 123 }))
      socket.receive(JSON.stringify(['task_event']))
      expect(handler).not.toHaveBeenCalled()

      socket.receive(JSON.stringify({ type: 'task_event', ok: true }))
      expect(handler).toHaveBeenCalledWith(expect.objectContaining({ ok: true }))
    })

    it('分发过程中退订（含退订其他订阅者）不影响本次事件送达', async () => {
      const ws = await loadWs()
      let offA = () => {}
      let offB = () => {}
      const a = vi.fn(() => {
        offA()
        offB()
      })
      const b = vi.fn()
      offA = ws.subscribeWs('task_event', a)
      offB = ws.subscribeWs('task_event', b)
      const socket = FakeWebSocket.instances[0]
      socket.open()

      socket.receive(JSON.stringify({ type: 'task_event', n: 1 }))
      // 先按当前快照完整分发，再让退订在下一轮生效
      expect(a).toHaveBeenCalledTimes(1)
      expect(b).toHaveBeenCalledTimes(1)

      socket.receive(JSON.stringify({ type: 'task_event', n: 2 }))
      expect(a).toHaveBeenCalledTimes(1)
      expect(b).toHaveBeenCalledTimes(1)
    })
  })
})
