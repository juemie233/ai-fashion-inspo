/** 评分页只读导航：随机评分 / 人物优先评分的返回入口。 */

import { expect, test } from '@playwright/test'

test('随机评分页：返回素材库入口可用', async ({ page }) => {
  await page.goto('/random-rating')
  await expect(page.getByRole('heading', { name: '随机评分' })).toBeVisible()
  await page.getByRole('button', { name: /返回素材库/ }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { name: '素材库' })).toBeVisible()
})

test('人物优先评分页：返回人物管理入口可用', async ({ page }) => {
  await page.goto('/person-rating')
  await expect(page.getByRole('heading', { name: '人物优先评分' })).toBeVisible()
  await page.getByRole('button', { name: /返回人物管理/ }).click()
  await expect(page).toHaveURL(/\/persons\b/)
  await expect(page.getByRole('heading', { name: '人物管理' })).toBeVisible()
})
