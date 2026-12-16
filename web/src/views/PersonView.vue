<script setup lang="ts">
/** 人物管理页：穿搭博主 / 职业模特 双 Tab（两类已物理拆分为独立表与 API）。
 *
 * 当前 Tab 同步到 URL query（?kind=blogger|model），刷新后保持；
 * 各 Tab 内的页码/搜索/筛选由 PersonListSection 持久化到同一 URL。
 */

import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { PersonKind } from '@/stores/persons'
import PersonListSection from '@/components/person/PersonListSection.vue'
import PersonBioPromptModal from '@/components/person/PersonBioPromptModal.vue'

const route = useRoute()
const router = useRouter()

/** 当前 Tab：初始从 URL 恢复（刷新/详情返回后保持），缺省穿搭博主 */
const activeKind = ref<PersonKind>(route.query.kind === 'model' ? 'model' : 'blogger')
/** 「AI 简介模板」弹窗开关（全局人物简介生成 Prompt，博主/模特共用） */
const bioPromptVisible = ref(false)

// Tab 切换时同步 URL：博主/模特的筛选与排序能力不同，不能把另一 Tab 的
// sort/source/rating_min 等参数带过去（例如 sort=rating 在模特接口会 422）。
watch(activeKind, (kind) => {
  router.replace({ path: '/persons', query: { kind } })
})

// 浏览器前进/后退或直接改 query 时同步当前 Tab
watch(
  () => route.query.kind,
  (kind) => {
    activeKind.value = kind === 'model' ? 'model' : 'blogger'
  },
)
</script>

<template>
  <div class="person-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">人物管理</h2>
        <a-typography-text type="secondary" style="font-size: 13px">
          穿搭博主与职业模特已独立管理：博主（平台主页/小红书号/CSV
          导入）与模特（写真照片组）业务逻辑分别演进
        </a-typography-text>
      </div>
      <div class="page-actions">
        <a-button
          type="secondary"
          title="编辑全局人物简介生成模板，所有博主与模特共用"
          @click="bioPromptVisible = true"
        >
          AI 简介模板（全局）
        </a-button>
        <!-- 优先评分只在穿搭博主 tab 出现：模特没有「作品评分」业务 -->
        <a-button
          v-if="activeKind === 'blogger'"
          type="secondary"
          @click="router.push('/person-rating')"
        >
          优先评分
        </a-button>
        <a-button type="primary" @click="router.push('/face-scan')">人脸库扫描</a-button>
      </div>
    </div>

    <a-tabs v-model:active-key="activeKind" type="line">
      <a-tab-pane key="blogger" title="穿搭博主">
        <PersonListSection v-if="activeKind === 'blogger'" kind="blogger" />
      </a-tab-pane>
      <a-tab-pane key="model" title="职业模特">
        <PersonListSection v-if="activeKind === 'model'" kind="model" />
      </a-tab-pane>
    </a-tabs>

    <PersonBioPromptModal v-model:visible="bioPromptVisible" />
  </div>
</template>

<style scoped>
.person-page {
  max-width: 1100px;
  margin: 0 auto;
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 16px;
}
.page-header h2 {
  margin: 0 0 4px;
}

.page-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* ── 印样台人物页：选角板式页眉 ── */
.person-page {
  max-width: 1280px;
  margin: 0 auto;
}

.page-header {
  align-items: flex-end;
  padding-bottom: 16px;
  margin-bottom: 18px;
  border-bottom: 1px solid var(--line);
}

.page-title {
  margin: 0 0 4px;
  font-size: 32px;
  font-weight: 600;
  line-height: 1.1;
  color: var(--ink);
}

.page-header :deep(.arco-typography) {
  font-size: 13px;
  color: var(--ink-2);
  max-width: 46em;
  line-height: 1.8;
}

@media (max-width: 767px) {
  .page-header {
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }

  .page-title {
    font-size: 26px;
  }
}

/* 768~900（iPad 竖屏）：页眉允许换行 */
@media (max-width: 900px) {
  .page-header {
    flex-wrap: wrap;
    gap: 10px;
  }
}
</style>
