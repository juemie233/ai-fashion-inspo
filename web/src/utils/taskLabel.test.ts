/**
 * taskLabel：任务类型元数据与采集平台标签的契约测试。
 */

import { describe, expect, it } from 'vitest'
import {
  SCRAPER_PLATFORM_LABELS,
  TASK_TYPE_ICONS,
  TASK_TYPE_LABELS,
  taskTypeTagColor,
} from './taskLabel'

describe('taskLabel', () => {
  it('spider_xhs_fetch 已登记中文标签、图标和颜色', () => {
    expect(TASK_TYPE_LABELS.spider_xhs_fetch).toBe('小红书 Spider_XHS 采集')
    expect(TASK_TYPE_ICONS.spider_xhs_fetch).toBeTruthy()
    expect(taskTypeTagColor('spider_xhs_fetch')).toBe('purple')
  })

  it('未知任务类型回退灰色，采集平台标签复用来源映射', () => {
    expect(taskTypeTagColor('unknown_type')).toBe('gray')
    expect(SCRAPER_PLATFORM_LABELS.xiaohongshu).toBe('小红书')
    expect(SCRAPER_PLATFORM_LABELS.douyin).toBe('抖音')
  })
})
