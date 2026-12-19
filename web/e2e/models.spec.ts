/** AI 模型管理核心链路：质量审核统计卡片与标签分析队列。 */

import { expect, test } from '@playwright/test'

test('质量审核统计卡片渲染（含通过率）', async ({ page }) => {
  await page.goto('/models?tab=review')
  await expect(page.getByText('待审核').first()).toBeVisible({ timeout: 10_000 })
  await expect(page.getByText('通过率').first()).toBeVisible()
})

test('分析质量统计卡片渲染（含平均耗时）', async ({ page }) => {
  await page.goto('/models?tab=quality')
  // 分析质量面板要等 /api/ai/quality-dashboard 返回后才渲染总览卡片；给慢接口留余量
  await expect(page.getByText('素材总数').first()).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('平均耗时').first()).toBeVisible({ timeout: 10_000 })
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('AI 模型管理：页签切换写入 URL 并在刷新后恢复', async ({ page }) => {
  await page.goto('/models')
  await expect(page.getByRole('heading', { name: 'AI 模型管理' })).toBeVisible()
  const tabs = page.locator('.model-page .arco-tabs-tab')
  await tabs.filter({ hasText: '参数调优' }).click()
  await expect(page).toHaveURL(/tab=settings/)
  await expect(page.locator('.model-page .arco-tabs-tab-active')).toHaveText('参数调优')

  await page.reload()
  await expect(page).toHaveURL(/tab=settings/)
  await expect(page.locator('.model-page .arco-tabs-tab-active')).toHaveText('参数调优')
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
