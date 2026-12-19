/** 上传页只读冒烟：入口渲染 + 选择图片进入待上传队列（不点击开始上传，不产生写请求）。 */

import { expect, test } from '@playwright/test'

/** 64×64 纯色 PNG：只用于浏览器端队列预览，不上传。 */
const PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAgUlEQVR4nNXOQREAIAzAsFL/IhCBCGQhYg+uUZB1z6ZM4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iTO34GpBwneApzlqIn/AAAAAElFTkSuQmCC'

test('上传页：拖拽区、文件选择与 URL 导入入口渲染', async ({ page }) => {
  await page.goto('/upload')
  await expect(page.getByRole('heading', { name: '上传素材' })).toBeVisible()
  await expect(page.getByText('上传穿搭素材')).toBeVisible()
  await expect(page.getByRole('button', { name: '选择文件' })).toBeVisible()
  await expect(page.getByRole('button', { name: '导入文件夹' })).toBeVisible()
  await expect(page.getByPlaceholder('或粘贴图片 URL 导入...')).toBeVisible()
  const urlImport = page.getByRole('button', { name: '导入', exact: true })
  await expect(urlImport).toBeDisabled()
  await page.getByPlaceholder('或粘贴图片 URL 导入...').fill('https://example.com/e2e.png')
  await expect(urlImport).toBeEnabled()
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})

test('上传页：选择图片只进入待上传队列，不自动上传', async ({ page }) => {
  const uploadRequests: string[] = []
  page.on('request', (req) => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/inspirations') {
      uploadRequests.push(req.url())
    }
  })

  await page.goto('/upload')
  await expect(page.getByText('上传穿搭素材')).toBeVisible()

  // 第一个隐藏 input 是「选择文件」；第二个是文件夹导入
  await page
    .locator('input[type="file"]')
    .first()
    .setInputFiles({
      name: 'e2e-queue.png',
      mimeType: 'image/png',
      buffer: Buffer.from(PNG_BASE64, 'base64'),
    })

  await expect(page.locator('.queue-section')).toBeVisible()
  await expect(page.locator('.queue-section')).toContainText('上传队列 (1)')
  await expect(page.locator('.queue-section')).toContainText('待上传 1')
  await expect(page.locator('.queue-card')).toHaveCount(1)
  await expect(page.getByText('上传选项')).toBeVisible()
  const start = page.getByRole('button', { name: '开始上传 (1 个)' })
  await expect(start).toBeVisible()
  await expect(start).toBeEnabled()

  // 给潜在自动上传请求留一点观察窗口；本用例不点「开始上传」
  await page.waitForTimeout(300)
  expect(uploadRequests).toEqual([])
})

test('上传页：清空队列需确认，取消保留、确认后清空', async ({ page }) => {
  await page.goto('/upload')
  await page
    .locator('input[type="file"]')
    .first()
    .setInputFiles({
      name: 'e2e-clear.png',
      mimeType: 'image/png',
      buffer: Buffer.from(PNG_BASE64, 'base64'),
    })
  await expect(page.locator('.queue-card')).toHaveCount(1)

  await page.getByRole('button', { name: '清空队列' }).click()
  const modal = page.locator('.arco-modal:visible').first()
  await expect(modal).toBeVisible({ timeout: 5000 })
  await expect(modal.getByText('确认清空待上传队列？')).toBeVisible()
  await modal.getByRole('button', { name: '取消' }).click()
  await expect(modal).toBeHidden({ timeout: 5000 })
  await expect(page.locator('.queue-card')).toHaveCount(1)

  await page.getByRole('button', { name: '清空队列' }).click()
  await expect(modal).toBeVisible({ timeout: 5000 })
  await modal
    .getByRole('button', { name: /确定|确认/ })
    .first()
    .click()
  await expect(page.locator('.queue-section')).toHaveCount(0)
  await expect(page.getByText('页面渲染出错')).toHaveCount(0)
})
