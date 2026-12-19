/** 数据洞察核心链路：操作审计日志表格。 */

import { expect, test } from '@playwright/test'

test('操作审计日志表格渲染', async ({ page }) => {
  await page.goto('/admin/insights')
  await expect(page.getByText('操作审计日志').first()).toBeVisible()
  await expect(page.locator('.arco-table-th').first()).toBeVisible()
  // 时间列内容为 nowrap（单行不换行）：渲染的 span 带 white-space 内联样式
  const nowrapSpan = page
    .locator('.arco-table-tr td:first-child span[style*="white-space"]')
    .first()
  if ((await nowrapSpan.count()) > 0) {
    await expect(nowrapSpan).toHaveCSS('white-space', 'nowrap')
  }
})

test('素材管理：子页面切换写入 URL 且刷新后恢复', async ({ page }) => {
  await page.goto('/admin')
  await expect(page.getByRole('heading', { name: '素材管理' })).toBeVisible()
  await expect(page.locator('.service-health')).toBeVisible({ timeout: 15_000 })

  const tabs = page.locator('.admin-page .arco-tabs-tab')
  await tabs.filter({ hasText: '垃圾桶' }).click()
  await expect(page).toHaveURL(/tab=trash/)
  await expect(page.getByText(/垃圾桶是空的|共 \d+ 个垃圾桶素材/).first()).toBeVisible({
    timeout: 15_000,
  })

  await tabs.filter({ hasText: '手机图剪裁' }).click()
  await expect(page).toHaveURL(/tab=crop/)
  await expect(page.getByText('裁剪模式')).toBeVisible({ timeout: 15_000 })

  await page.reload()
  await expect(page).toHaveURL(/tab=crop/)
  await expect(page.getByText('裁剪模式')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('素材管理：数据维护重置需三步确认，取消后不发重置请求', async ({ page }) => {
  await page.goto('/admin?tab=maintenance')
  await expect(page.getByRole('heading', { name: '素材管理' })).toBeVisible()
  await expect(page.getByText('重置所有数据').first()).toBeVisible({ timeout: 15_000 })

  const writeRequests: string[] = []
  page.on('request', (req) => {
    if (req.method() === 'POST') writeRequests.push(req.url())
  })

  await page.getByRole('button', { name: '重置所有数据', exact: true }).click()
  await page.getByRole('button', { name: '第一次确认：确定要删除所有数据吗？' }).click()
  const pop = page.locator('.arco-popconfirm')
  await expect(pop).toBeVisible({ timeout: 5000 })
  await pop
    .getByRole('button', { name: /确定|确认/ })
    .first()
    .click()

  await expect(page.getByText(/最后确认：此操作不可恢复/)).toBeVisible({ timeout: 5000 })
  await expect(page.getByRole('button', { name: '确认重置' })).toBeDisabled()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByRole('button', { name: '重置所有数据', exact: true })).toBeVisible()
  await page.waitForTimeout(300)
  expect(writeRequests).toEqual([])
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
