/** 标签高级管理：左侧面板切换与批量高级编辑抽屉打开/关闭（只读，不提交修改）。 */

import { expect, test } from '@playwright/test'

test('标签高级管理：面板切换与批量高级编辑抽屉可打开关闭', async ({ page }) => {
  await page.goto('/tags/advanced')
  await expect(page.getByRole('heading', { name: '标签高级管理' })).toBeVisible()

  const nav = page.locator('.adv-nav-item')
  await expect(nav.first()).toHaveClass(/active/)
  const historyItem = nav.filter({ hasText: '历史记录' })
  await historyItem.click()
  await expect(historyItem).toHaveClass(/active/)
  await expect(page.locator('.adv-workspace')).toBeVisible()

  await page.getByRole('button', { name: '批量高级编辑' }).click()
  const drawer = page.locator('.arco-drawer')
  await expect(drawer).toBeVisible({ timeout: 5000 })
  await expect(drawer.getByText('批量高级编辑').first()).toBeVisible()
  await drawer.locator('.arco-drawer-close-btn').click()
  await expect(drawer).toBeHidden({ timeout: 5000 })
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
