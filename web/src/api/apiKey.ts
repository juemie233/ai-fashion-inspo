/** 读取前端 API Key：优先 localStorage，其次构建时环境变量。 */

export function getApiKey(): string {
  try {
    return localStorage.getItem('apiKey') || import.meta.env.VITE_API_KEY || ''
  } catch {
    return import.meta.env.VITE_API_KEY || ''
  }
}
