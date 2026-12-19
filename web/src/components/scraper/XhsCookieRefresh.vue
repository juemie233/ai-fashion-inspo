<script setup lang="ts">
/** 小红书 Cookie 一键刷新：兼容薄包装，实际逻辑在 CookieRefreshControl。 */

import CookieRefreshControl from './CookieRefreshControl.vue'
import type { CookieRefreshResult } from '@/api/scraper'

const emit = defineEmits<{ (e: 'refreshed', data: CookieRefreshResult): void }>()
</script>

<template>
  <CookieRefreshControl platform="xiaohongshu" @refreshed="emit('refreshed', $event)" />
</template>
