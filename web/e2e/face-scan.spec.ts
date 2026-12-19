/** 人脸库扫描：结果区页签切换只读冒烟（不触发扫描/注册）。 */

import { expect, test } from '@playwright/test'

test('人脸库扫描：结果区页签可切换', async ({ page }) => {
  await page.goto('/face-scan')
  await expect(page.getByRole('heading', { name: '人脸库扫描' })).toBeVisible()

  const tabs = page.locator('.results-card .arco-tabs-tab')
  for (const label of ['批量注册', '已确认', '未匹配人脸', '聚合分组']) {
    const tab = tabs.filter({ hasText: label }).first()
    await expect(tab).toBeVisible()
    await tab.click()
    await expect(page.locator('.results-card .arco-tabs-tab-active').first()).toContainText(label)
  }
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
