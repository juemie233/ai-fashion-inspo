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

test('高级搜索页：筛选面板展开更多筛选并收起', async ({ page }) => {
  await page.goto('/search')
  const panel = page.locator('.filter-panel')
  await expect(panel).toBeVisible()

  await panel.locator('.arco-collapse-item-header', { hasText: '更多筛选' }).click()
  const more = panel.locator('.more-filters')
  await expect(more.getByText('来源', { exact: true })).toBeVisible()
  await expect(more.getByText('媒体', { exact: true })).toBeVisible()
  await expect(more.getByText('分析状态', { exact: true })).toBeVisible()
  await expect(more.getByText('评分', { exact: true })).toBeVisible()
  await expect(more.getByText('仅看已收藏')).toBeVisible()

  await panel.getByRole('button', { name: '收起' }).click()
  await expect(panel).toBeHidden()
  const expand = page.getByRole('button', { name: '展开筛选' })
  await expect(expand).toBeVisible()
  await expand.click()
  await expect(panel).toBeVisible()
})

test('高级搜索页：结果密度可在紧凑/宽松间切换', async ({ page }) => {
  await page.goto('/search')
  const compact = page.getByRole('button', { name: '紧凑' })
  const comfortable = page.getByRole('button', { name: '宽松' })
  await expect(compact).toBeVisible()
  await compact.click()
  await expect(compact).toHaveClass(/arco-btn-primary/)
  await comfortable.click()
  await expect(comfortable).toHaveClass(/arco-btn-primary/)
  await expect(compact).not.toHaveClass(/arco-btn-primary/)
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
