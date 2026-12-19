/** Vue Router 路由配置。 */

import { createRouter, createWebHistory } from 'vue-router'
import { nextTick } from 'vue'
import { resolveDocumentTitle } from '@/utils/pageTitle'
import { getMainContentEl, scrollPageToTop } from '@/utils/pageScroll'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      name: 'home',
      component: () => import('@/views/HomeView.vue'),
      meta: { title: '素材库' },
    },
    {
      path: '/upload',
      name: 'upload',
      component: () => import('@/views/UploadView.vue'),
      meta: { title: '上传素材' },
    },
    {
      path: '/generate',
      name: 'generate',
      component: () => import('@/views/GenerateView.vue'),
      meta: { title: '本地出图' },
    },
    {
      path: '/garments',
      name: 'garments',
      component: () => import('@/views/GarmentLibraryView.vue'),
      meta: { title: '服饰鞋履素材库' },
    },
    {
      path: '/collections',
      name: 'collections',
      component: () => import('@/views/CollectionsView.vue'),
      meta: { title: '收藏合集' },
    },
    {
      path: '/favorites',
      name: 'favorites',
      component: () => import('@/views/FavoritesCenterView.vue'),
      meta: { title: '收藏中心' },
    },
    {
      path: '/model-photos',
      name: 'model-photos',
      component: () => import('@/views/ModelPhotoUploadView.vue'),
      meta: { title: '添加模特照片' },
    },
    {
      path: '/search',
      name: 'search',
      component: () => import('@/views/SearchView.vue'),
      meta: { title: '高级搜索' },
    },
    {
      path: '/detail/:id',
      name: 'detail',
      component: () => import('@/views/DetailView.vue'),
      meta: { title: '素材详情' },
    },
    {
      path: '/scraper',
      name: 'scraper',
      component: () => import('@/views/ScraperView.vue'),
      meta: { title: '采集管理' },
    },
    {
      path: '/tags',
      name: 'tags',
      component: () => import('@/views/TagManageView.vue'),
      meta: { title: '标签管理' },
    },
    {
      path: '/tags/advanced',
      name: 'tags-advanced',
      component: () => import('@/views/TagAdvancedManageView.vue'),
      meta: { title: '标签高级管理' },
    },
    {
      path: '/persons',
      name: 'persons',
      component: () => import('@/views/PersonView.vue'),
      meta: { title: '人物管理' },
    },
    {
      path: '/persons/:id',
      name: 'person-detail',
      component: () => import('@/views/PersonDetailView.vue'),
      meta: { title: '人物详情' },
    },
    {
      path: '/face-scan',
      name: 'face-scan',
      component: () => import('@/views/FaceScanView.vue'),
      meta: { title: '人脸库扫描' },
    },
    {
      path: '/models',
      name: 'models',
      component: () => import('@/views/ModelManageView.vue'),
      meta: { title: 'AI 模型管理' },
    },
    {
      path: '/admin',
      name: 'admin',
      component: () => import('@/views/AdminView.vue'),
      meta: { title: '素材管理' },
    },
    {
      path: '/admin/governance',
      name: 'admin-governance',
      component: () => import('@/views/GovernanceView.vue'),
      meta: { title: '数据治理' },
    },
    {
      path: '/admin/insights',
      name: 'admin-insights',
      component: () => import('@/views/InsightsView.vue'),
      meta: { title: '数据洞察' },
    },
    {
      path: '/tasks',
      name: 'tasks',
      component: () => import('@/views/TaskManageView.vue'),
      meta: { title: '任务管理' },
    },
    {
      path: '/random-rating',
      name: 'random-rating',
      component: () => import('@/views/RandomRatingView.vue'),
      meta: { title: '随机评分' },
    },
    {
      // 人物优先评分：按「最缺评分」的博主排队逐张评图（入口在人物管理·博主 tab）
      path: '/person-rating',
      name: 'person-rating',
      component: () => import('@/views/PersonRatingView.vue'),
      meta: { title: '人物优先评分' },
    },
    {
      // 404 兜底：未知路径重定向首页，避免白屏
      path: '/:pathMatch(.*)*',
      redirect: '/',
    },
  ],
  // AppLayout 把滚动容器从 body 改成了 .main-content；Vue Router 默认只滚 window，
  // 这里接管：新页面回顶部，浏览器前进/后退尽量恢复原来的主内容滚动位置。
  scrollBehavior(_to, _from, savedPosition) {
    void nextTick(() => {
      const main = getMainContentEl()
      if (savedPosition && main) {
        main.scrollTo({ top: savedPosition.top, behavior: 'auto' })
      } else {
        scrollPageToTop('auto')
      }
    })
    return false
  },
})

// 更新页面标题：页面[-子页面] + 站点名。
// 子页面（?tab= / ?kind=）的标签表在 utils/pageTitle.ts；切页签会触发一次导航，
// 因此标题随 URL 自动更新。状态只存在 localStorage / 组件 ref 的页面（采集管理）
// 由该视图自己调 composables/usePageTitle 覆盖。
router.afterEach((to) => {
  document.title = resolveDocumentTitle(to)
})

export default router
