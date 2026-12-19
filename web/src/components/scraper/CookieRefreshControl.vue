<script setup lang="ts">
/**
 * 平台 Cookie 一键刷新通用控件：读取本机浏览器登录态 → 写入对应平台配置。
 *
 * Cookie 不返回前端、不写日志；读取时浏览器通常需要完全关闭。
 */

import { ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import {
  refreshPlatformCookie,
  type CookieRefreshPlatform,
  type CookieRefreshResult,
} from '@/api/scraper'
import { getApiErrorMessage } from '@/utils/apiError'

const props = defineProps<{ platform: CookieRefreshPlatform }>()
const emit = defineEmits<{ (e: 'refreshed', data: CookieRefreshResult): void }>()

const BROWSER_OPTIONS = [
  { label: 'Edge', value: 'edge' },
  { label: 'Chrome', value: 'chrome' },
  { label: 'Firefox', value: 'firefox' },
  { label: 'Chromium', value: 'chromium' },
]

const CONFIG = {
  douyin: {
    label: '抖音 Cookie',
    button: '一键获取抖音 Cookie',
    storageKey: 'fashion-inspo:f2-cookie-browser',
    tip: '需先在浏览器登录抖音；读取时通常要完全关闭该浏览器。Cookie 不会显示在页面上。',
    errorFallback: '获取抖音 Cookie 失败',
    warningFallback: (state: string) =>
      `Cookie 已写入，但暂时无法通过抖音接口验证（${state || '未知原因'}）`,
    success: (browser: string, data: CookieRefreshResult) =>
      `已从 ${browser} 读取 Cookie 并更新 f2 配置（${data.cookie_fields} 个字段）` +
      (data.verified ? '，登录态已验证' : ''),
  },
  xiaohongshu: {
    label: '小红书 Cookie',
    button: '一键获取小红书 Cookie',
    storageKey: 'fashion-inspo:xhs-cookie-browser',
    tip: '需先在浏览器登录小红书；读取时通常要完全关闭该浏览器。Cookie 不会显示在页面上。',
    errorFallback: '获取小红书 Cookie 失败',
    warningFallback: (state: string) =>
      `Cookie 已写入，但暂时无法验证小红书登录态（${state || '未知原因'}）`,
    success: (browser: string, data: CookieRefreshResult) =>
      `已从 ${browser} 读取小红书 Cookie（${data.cookie_fields} 个字段）` +
      (data.verified ? '，登录态已验证' : ''),
  },
} as const

function savedBrowser(storageKey: string): string {
  try {
    return localStorage.getItem(storageKey) || 'edge'
  } catch {
    return 'edge'
  }
}

const cfg = CONFIG[props.platform]
const browser = ref(savedBrowser(cfg.storageKey))
const loading = ref(false)

watch(browser, (value) => {
  try {
    localStorage.setItem(cfg.storageKey, value)
  } catch {
    /* 隐私模式忽略 */
  }
})

async function refreshCookie(): Promise<void> {
  if (loading.value) return
  loading.value = true
  try {
    const data = await refreshPlatformCookie(props.platform, browser.value)
    if (data.verified === false) {
      Message.warning(data.message || cfg.warningFallback(data.state || ''))
    } else {
      Message.success(cfg.success(browser.value, data))
    }
    emit('refreshed', data)
  } catch (e) {
    Message.error(getApiErrorMessage(e, cfg.errorFallback))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="cookie-refresh">
    <span class="cookie-refresh-label">{{ cfg.label }}</span>
    <a-select v-model="browser" size="small" style="width: 110px">
      <a-option v-for="item in BROWSER_OPTIONS" :key="item.value" :value="item.value">
        {{ item.label }}
      </a-option>
    </a-select>
    <a-button size="small" :loading="loading" @click="refreshCookie">
      {{ cfg.button }}
    </a-button>
    <span class="cookie-refresh-tip">{{ cfg.tip }}</span>
  </div>
</template>

<style scoped>
.cookie-refresh {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
}
.cookie-refresh-label {
  font-size: 13px;
  color: var(--ink-2);
}
.cookie-refresh-tip {
  font-size: 12px;
  color: var(--ink-3);
}
</style>
