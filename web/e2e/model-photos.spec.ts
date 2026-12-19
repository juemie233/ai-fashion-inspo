/** 添加模特照片：选择文件夹只进入预览队列，不自动导入。 */

import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'

/** 64×64 纯色 PNG：只用于浏览器端本地预览，不上传。 */
const PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAgUlEQVR4nNXOQREAIAzAsFL/IhCBCGQhYg+uUZB1z6ZM4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iRO4iTO34GpBwneApzlqIn/AAAAAElFTkSuQmCC'

test('添加模特照片：选择文件夹进入预览，不自动上传', async ({ page }) => {
  await page.goto('/model-photos')
  await expect(page.getByRole('heading', { name: '添加模特照片' })).toBeVisible()
  await expect(page.getByText('第一步 · 选择人物')).toBeVisible()
  await expect(page.getByText('第二步 · 选择文件夹')).toBeVisible()

  let mutated = false
  page.on('request', (req) => {
    const method = req.method()
    if (method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') mutated = true
  })

  const folder = mkdtempSync(join(tmpdir(), 'e2e-model-photos-'))
  try {
    writeFileSync(join(folder, 'e2e-model.png'), Buffer.from(PNG_BASE64, 'base64'))
    await page.locator('input[type="file"][webkitdirectory]').setInputFiles(folder)

    await expect(page.locator('.preview-grid img[alt="e2e-model.png"]')).toBeVisible({
      timeout: 10_000,
    })
    await expect(page.locator('.thumb-cell')).toHaveCount(1)
    await expect(page.getByRole('button', { name: '开始导入' })).toBeVisible()
    await expect(page.getByPlaceholder('默认取文件夹名，可修改')).toHaveValue(/e2e-model-photos-/)
    await page.waitForTimeout(300)
    expect(mutated).toBe(false)
    await expect(page.getByText('页面渲染出错')).toHaveCount(0)
  } finally {
    rmSync(folder, { recursive: true, force: true })
  }
})
