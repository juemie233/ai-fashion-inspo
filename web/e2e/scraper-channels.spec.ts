/** 采集管理通道切换与 Spider_XHS 卡片：只读冒烟，不创建任务、不读取浏览器 Cookie。 */

import { expect, test, type Page } from '@playwright/test'

function waitSpiderStatus(page: Page) {
  return page.waitForResponse(
    (resp) => resp.url().includes('/api/spider-xhs/status') && resp.status() === 200,
    { timeout: 15_000 },
  )
}

test('采集管理：三通道切换并保留已挂载面板', async ({ page }) => {
  await page.goto('/scraper')
  await expect(page.getByRole('heading', { name: '采集管理' })).toBeVisible()

  const tabs = page.locator('.channel-tab')
  await expect(tabs).toHaveCount(3)
  await expect(tabs.nth(0)).toContainText('抖音 · f2 通道')
  await expect(tabs.nth(1)).toContainText('小红书 · Spider_XHS')
  await expect(tabs.nth(2)).toContainText('CDP 浏览器通道')

  // 默认停在抖音 f2 通道；其他通道首次访问才挂载
  await expect(tabs.nth(0)).toHaveClass(/is-active/)
  await expect(page.locator('[data-channel="f2"]')).toBeVisible()
  await expect(page.getByText('一键获取素材（抖音 · f2）')).toBeVisible()
  await expect(page.locator('[data-channel="spider"]')).toHaveCount(0)

  await Promise.all([waitSpiderStatus(page), tabs.nth(1).click()])
  await expect(tabs.nth(1)).toHaveClass(/is-active/)
  await expect(page.locator('[data-channel="spider"]')).toBeVisible()
  await expect(page.locator('[data-channel="f2"]')).toBeHidden()

  const card = page.locator('.sxh-card')
  await expect(card).toBeVisible()
  await expect(card.locator('.sxh-title')).toContainText('Spider_XHS 通道')
  // 状态检测完成后一定是三种合法状态之一（环境就绪 / 环境未就绪 / 检测失败）
  await expect(
    card
      .locator('.arco-tag')
      .filter({ hasText: /环境就绪|环境未就绪|检测失败/ })
      .first(),
  ).toBeVisible({ timeout: 15_000 })
  await expect(card.getByText('采集模式')).toBeVisible()
  await expect(card.getByRole('button', { name: '一键获取小红书 Cookie' })).toBeVisible()
  // 未填目标时「开始采集」必须禁用，避免误提交
  const startButton = card.getByRole('button', { name: '开始采集' })
  await expect(startButton).toBeVisible()
  await expect(startButton).toBeDisabled()

  await tabs.nth(2).click()
  await expect(page.locator('[data-channel="cdp"]')).toBeVisible()
  await expect(page.getByText(/新建 CDP 采集任务/).first()).toBeVisible()
  await expect(page.locator('[data-channel="spider"]')).toBeHidden()

  // 切回 f2：组件不销毁，历史入口仍在
  await tabs.nth(0).click()
  await expect(page.locator('[data-channel="f2"]')).toBeVisible()
  await expect(page.getByText('一键获取素材（抖音 · f2）')).toBeVisible()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('Spider_XHS 卡片：刷新状态调用状态接口且不触发任务提交', async ({ page }) => {
  const statusCalls: string[] = []
  const submitCalls: string[] = []
  page.on('request', (req) => {
    if (req.url().includes('/api/spider-xhs/status')) statusCalls.push(req.url())
    if (req.url().includes('/api/spider-xhs/fetch')) submitCalls.push(req.url())
  })

  await page.goto('/scraper')
  const tabs = page.locator('.channel-tab')
  await Promise.all([waitSpiderStatus(page), tabs.nth(1).click()])

  const card = page.locator('.sxh-card')
  await expect(card.locator('.sxh-alert, .sxh-status--ok').first()).toBeVisible({
    timeout: 15_000,
  })
  const before = statusCalls.length
  await Promise.all([
    waitSpiderStatus(page),
    card.getByRole('button', { name: '刷新状态' }).click(),
  ])
  expect(statusCalls.length).toBeGreaterThan(before)
  expect(submitCalls).toEqual([])
  await expect(card.locator('.sxh-alert, .sxh-status--ok').first()).toBeVisible()
})

test('Spider_XHS 通道选择持久化并在刷新后恢复', async ({ page }) => {
  await page.goto('/scraper')
  const tabs = page.locator('.channel-tab')
  await Promise.all([waitSpiderStatus(page), tabs.nth(1).click()])
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('scraper-active-channel')))
    .toBe('spider')

  await Promise.all([waitSpiderStatus(page), page.reload()])
  await expect(tabs.nth(1)).toHaveClass(/is-active/)
  await expect(page.locator('[data-channel="spider"]')).toBeVisible()
  // 刷新后只挂载持久化的 Spider_XHS 通道，不额外挂载 f2
  await expect(page.locator('[data-channel="f2"]')).toHaveCount(0)
})

test('采集管理：源配置与定时采集页签可打开', async ({ page }) => {
  await page.goto('/scraper')
  await expect(page.getByRole('heading', { name: '采集管理' })).toBeVisible()

  const topTabs = page.locator('.scraper-page > .arco-tabs .arco-tabs-tab')
  await topTabs.filter({ hasText: '源配置' }).click()
  await expect(page.locator('.cookie-cards')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('小红书 Cookie').first()).toBeVisible()
  await expect(page.getByRole('button', { name: '一键获取小红书 Cookie' }).first()).toBeVisible()

  await topTabs.filter({ hasText: '定时采集' }).click()
  await expect(page.getByText('新建定时计划')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('计划列表')).toBeVisible()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
