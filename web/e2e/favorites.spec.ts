/** 收藏中心：概览渲染与「待整理」视图切换。 */

import { expect, test } from '@playwright/test'

test('收藏中心：概览与待整理页签切换且内容渲染', async ({ page }) => {
  await page.goto('/favorites')
  await expect(page.getByRole('heading', { name: '收藏中心' })).toBeVisible()

  const tabs = page.locator('.fav-tabs .arco-tabs-tab')
  await expect(tabs.filter({ hasText: '概览' })).toBeVisible()
  await expect(page.getByText('最近收藏').first()).toBeVisible({ timeout: 15_000 })

  await tabs.filter({ hasText: '待整理' }).click()
  await expect(page.locator('.cleanup-panel')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('清理摘要')).toBeVisible()
  await expect(page.locator('.cleanup-section').first()).toBeVisible()
  // 展开「缺失文件」卡片（只读展示，不点取消收藏）
  await page.locator('.cleanup-card', { hasText: '缺失文件' }).first().click()
  await expect(page.locator('.cleanup-list')).toBeVisible({ timeout: 5000 })
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
