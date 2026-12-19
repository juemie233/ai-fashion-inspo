/** 素材详情页：使用数据工厂创建临时素材，验证详情渲染后清理。 */

import { expect, test } from '@playwright/test'
import { createInspiration, deleteInspiration } from './factories'

test('素材详情页：工厂素材可打开并展示来源信息与操作入口', async ({ page, request }) => {
  test.setTimeout(60_000)
  const id = await createInspiration(request)
  try {
    await page.goto(`/detail/${id}`)
    await expect(page.getByText('素材详情').first()).toBeVisible({ timeout: 15_000 })
    await expect(page.locator('img.main-image')).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('E2E 数据工厂').first()).toBeVisible({ timeout: 15_000 })
    await expect(page.getByRole('button', { name: '下载原图' })).toBeVisible()
    await expect(page.getByRole('button', { name: '移入垃圾桶' })).toBeVisible()
    await expect(page.getByText('页面渲染出错')).toHaveCount(0)
  } finally {
    await deleteInspiration(request, id)
  }
})

test('素材详情页：不存在的素材 ID 显示加载失败提示且不白屏', async ({ page }) => {
  await page.goto('/detail/e2e-no-such-inspiration-id')
  await expect(page.getByText('加载素材详情失败')).toBeVisible({ timeout: 10_000 })
  await expect(page.getByText('素材详情').first()).toBeVisible()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
