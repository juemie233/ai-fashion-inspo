/** 高级搜索页：入口渲染 + 关键词搜索只读链路。 */

import { expect, test } from '@playwright/test'

test('高级搜索页：搜索框、筛选入口与结果区渲染', async ({ page }) => {
  await page.goto('/search')
  await expect(page.getByRole('heading', { name: '高级搜索' })).toBeVisible()
  await expect(page.getByPlaceholder(/搜索标签、颜色、关键词/)).toBeVisible()
  await expect(page.getByRole('button', { name: /更多筛选|收起/ }).first()).toBeVisible()
  await expect(page.locator('.result-panel')).toBeVisible()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('高级搜索页：输入关键词回车触发搜索并渲染结果或空态', async ({ page }) => {
  await page.goto('/search')
  const input = page.getByPlaceholder(/搜索标签、颜色、关键词/)
  await input.fill('e2e-no-such-keyword-9f3a')

  await Promise.all([
    page.waitForResponse(
      (resp) =>
        new URL(resp.url()).pathname === '/api/search' &&
        resp.request().method() === 'GET' &&
        resp.ok(),
      { timeout: 20_000 },
    ),
    input.press('Enter'),
  ])

  await expect(page.locator('.result-panel')).toBeVisible()
  await expect(
    page.locator('.result-count, .no-result-hint, .result-panel .arco-empty').first(),
  ).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
