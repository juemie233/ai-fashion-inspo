/** 收藏合集页：侧栏与内容区只读渲染。 */

import { expect, test } from '@playwright/test'

test('收藏合集页：合集侧栏与新建入口渲染', async ({ page }) => {
  await page.goto('/collections')
  const list = page.locator('.collection-list')
  await expect(list).toBeVisible({ timeout: 15_000 })
  await expect(list.getByText(/合集（\d+）/)).toBeVisible()
  await expect(list.getByRole('button', { name: /手动/ }).first()).toBeVisible()
  await expect(list.getByRole('button', { name: '智能', exact: true })).toBeVisible()
  await expect(page.locator('.collections-page')).toBeVisible()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
