<script setup lang="ts">
/** f2 抖音 Cookie 一键刷新：兼容薄包装，实际逻辑在 CookieRefreshControl。 */

import CookieRefreshControl from './CookieRefreshControl.vue'
import type { CookieRefreshResult } from '@/api/scraper'

const emit = defineEmits<{ (e: 'refreshed', data: CookieRefreshResult): void }>()
</script>

<template>
  <CookieRefreshControl platform="douyin" @refreshed="emit('refreshed', $event)" />
</template>
