/** 原生 fetch 封装：与 axios 实例共用 baseURL / X-API-Key。
 *
 * SSE 流式进度（模型下载、试跑）无法走 axios 响应拦截器，统一从这里走，
 * 避免各处直接 fetch 丢掉 API Key 认证、或各拼一套 baseURL。
 * 不主动设置 Content-Type：FormData 必须让浏览器自动生成 boundary。
 */

import apiClient from './client'

/** 与 api/client.ts 的 getApiKey 同口径；单独读取避免测试只 mock 默认导出时缺命名导出。 */
function readApiKey(): string {
  try {
    return localStorage.getItem('apiKey') || import.meta.env.VITE_API_KEY || ''
  } catch {
    return import.meta.env.VITE_API_KEY || ''
  }
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const base = apiClient.defaults.baseURL || '/api'
  const isAbsolute = /^https?:\/\//i.test(path)
  const url = isAbsolute
    ? path
    : path.startsWith(`${base}/`) || path === base
      ? path
      : `${base}${path.startsWith('/') ? '' : '/'}${path}`
  const headers = new Headers(init.headers)
  const apiKey = readApiKey()
  if (apiKey && !headers.has('X-API-Key')) headers.set('X-API-Key', apiKey)
  return fetch(url, { ...init, headers })
}
