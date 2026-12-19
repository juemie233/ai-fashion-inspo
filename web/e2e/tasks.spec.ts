/** 任务管理核心链路：表格渲染、状态标签、刷新与类型筛选。 */

import { expect, test } from '@playwright/test'

test('任务管理表格渲染正常（不再停留加载态）', async ({ page }) => {
  await page.goto('/tasks')
  await expect(page.getByText('任务管理').first()).toBeVisible()
  // 表格渲染（表头 + 至少一行数据）
  const taskTable = page.locator('[aria-label="任务列表"]')
  await expect(taskTable.locator('.arco-table-th').first()).toBeVisible()
  const rows = taskTable.locator('.arco-table-tr:visible')
  await expect(rows.first()).toBeVisible({ timeout: 10_000 })
  // 状态列有状态标签（StatusTag 宿主节点内渲染色块）
  await expect(taskTable.locator('.status-tag-host').first()).toBeVisible()
  // 页面无渲染错误（错误边界占位不出现）
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('任务管理刷新按钮可用，点击后重新请求任务列表', async ({ page }) => {
  await page.goto('/tasks')
  await expect(page.locator('.summary')).toContainText(/共 \d+ 条/, { timeout: 10_000 })
  const refresh = page.locator('.toolbar').getByRole('button', { name: '刷新' }).first()
  await expect(refresh).toBeVisible()

  await Promise.all([
    page.waitForResponse(
      (resp) => new URL(resp.url()).pathname === '/api/tasks/unified' && resp.ok(),
      { timeout: 10_000 },
    ),
    refresh.click(),
  ])
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('任务管理：类型筛选支持「小红书 Spider_XHS 采集」', async ({ page }) => {
  await page.goto('/tasks')
  await expect(page.locator('.summary')).toContainText(/共 \d+ 条/, { timeout: 10_000 })

  const typeSelect = page.locator('.toolbar .arco-select').first()
  await typeSelect.click()
  const option = page.locator('.arco-select-option', { hasText: '小红书 Spider_XHS 采集' }).first()
  await expect(option).toBeVisible({ timeout: 5000 })

  await Promise.all([
    page.waitForResponse((resp) => {
      const url = new URL(resp.url())
      return (
        url.pathname === '/api/tasks/unified' &&
        url.searchParams.get('type') === 'spider_xhs_fetch' &&
        resp.ok()
      )
    }),
    option.click(),
  ])

  await expect(typeSelect).toContainText('小红书 Spider_XHS 采集')
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
