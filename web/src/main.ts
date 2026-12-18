/** Vue 应用入口：初始化 Arco Design、Router、Pinia 并挂载。 */

import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ArcoVue from '@arco-design/web-vue'
import '@arco-design/web-vue/dist/arco.css'
import '@/styles/arco-theme.css'
import '@/styles/responsive.css'
import App from './App.vue'
import router from './router'
import { logger } from './utils/logger'
import { fetchTaskTypes } from './api/tasks'
import { applyTaskTypeContract } from './utils/taskPresentation'
import { useUiStore } from './stores/ui'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
// Arco Design 全量注册（迁移完成，naive-ui 依赖已在 package.json 移除）
app.use(ArcoVue)

// 尽早解析并写入主题（在挂载前），避免刷新时先出现浅色闪屏
useUiStore(pinia).initTheme()

// 全局错误兜底：组件树未捕获的渲染/异步错误统一记录，避免静默失败。
// 渲染错误的用户可见降级由 ErrorBoundary 组件承担（App.vue 已包裹路由视图）。
app.config.errorHandler = (err, _instance, info) => {
  logger.error('[Vue 全局错误]', { info, error: err instanceof Error ? err.message : err })
}

app.mount('#app')

// 任务类型/动作契约以后端为准；接口失败时 taskPresentation 保留内置默认清单。
void fetchTaskTypes()
  .then(applyTaskTypeContract)
  .catch((error) => logger.debug('[任务类型契约] 拉取失败，使用内置默认清单', error))
