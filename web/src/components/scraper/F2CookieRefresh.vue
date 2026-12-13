<script setup lang="ts">
/**
 * f2 抖音 Cookie 一键刷新：读取本机浏览器登录态 → 写回 f2 的 app.yaml。
 *
 * 浏览器读取依赖 f2 的 browser_cookie3；Cookie 不返回前端、不写日志。
 * 读取时浏览器通常需要完全关闭（Chrome/Edge 会锁 Cookie 数据库）。
 */

import { ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { getApiErrorMessage } from '@/utils/apiError'

interface CookieRefreshResult {
  ok: boolean
  browser: string
  cookie_source: string
  cookie_fields: number
  cookie_len: number
  verified?: boolean | null
  state?: string
  message?: string
}

const emit = defineEmits<{ (e: 'refreshed', data: CookieRefreshResult): void }>()

const BROWSER_OPTIONS = [
  { label: 'Edge', value: 'edge' },
  { label: 'Chrome', value: 'chrome' },
  { label: 'Firefox', value: 'firefox' },
  { label: 'Chromium', value: 'chromium' },
]
const STORAGE_KEY = 'fashion-inspo:f2-cookie-browser'

function savedBrowser(): string {
  try {
    return localStorage.getItem(STORAGE_KEY) || 'edge'
  } catch {
    return 'edge'
  }
}

const browser = ref(savedBrowser())
const loading = ref(false)

watch(browser, (value) => {
  try {
    localStorage.setItem(STORAGE_KEY, value)
  } catch {
    /* 隐私模式忽略 */
  }
})

async function refreshCookie(): Promise<void> {
  if (loading.value) return
  loading.value = true
  try {
    const { data } = await apiClient.post<CookieRefreshResult>('/scraper/f2-cookie/refresh', null, {
      params: { browser: browser.value },
    })
    if (data.verified === false) {
      Message.warning(
        data.message || `Cookie 已写入，但暂时无法通过抖音接口验证（${data.state || '未知原因'}）`,
      )
    } else {
      Message.success(
        `已从 ${browser.value} 读取 Cookie 并更新 f2 配置（${data.cookie_fields} 个字段）` +
          (data.verified ? '，登录态已验证' : ''),
      )
    }
    emit('refreshed', data)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '获取抖音 Cookie 失败'))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="f2cookie">
    <span class="f2cookie-label">抖音 Cookie</span>
    <a-select v-model="browser" size="small" style="width: 110px">
      <a-option v-for="item in BROWSER_OPTIONS" :key="item.value" :value="item.value">
        {{ item.label }}
      </a-option>
    </a-select>
    <a-button size="small" :loading="loading" @click="refreshCookie">
      一键获取抖音 Cookie
    </a-button>
    <span class="f2cookie-tip">
      需先在浏览器登录抖音；读取时通常要完全关闭该浏览器。Cookie 不会显示在页面上。
    </span>
  </div>
</template>

<style scoped>
.f2cookie {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
}
.f2cookie-label {
  font-size: 13px;
  color: var(--ink-2);
}
.f2cookie-tip {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
