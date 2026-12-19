/** 其余前端页面只读冒烟：标题渲染 + 无渲染错误占位。 */

import { expect, test } from '@playwright/test'

const PAGES = [
  { path: '/favorites', heading: '收藏中心' },
  { path: '/tags/advanced', heading: '标签高级管理' },
  { path: '/face-scan', heading: '人脸库扫描' },
  { path: '/model-photos', heading: '添加模特照片' },
  { path: '/admin', heading: '素材管理' },
  { path: '/person-rating', heading: '人物优先评分' },
] as const

for (const item of PAGES) {
  test(`${item.heading}页可打开且无渲染错误`, async ({ page }) => {
    await page.goto(item.path)
    await expect(page.getByRole('heading', { name: item.heading })).toBeVisible({
      timeout: 15_000,
    })
    await expect(page.getByText('页面渲染出错')).toHaveCount(0)
  })
}
