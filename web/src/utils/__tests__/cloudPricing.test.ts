/** 云端出图费用估算：多张输入图收费、首张免费、输出像素档位与多姿态重复请求。 */

import { describe, expect, it } from 'vitest'
import { cloudOutputPrice, estimateCloudCost, type CloudPricingModel } from '../cloudPricing'

const flash: CloudPricingModel = {
  costPerImage: 0.12,
  costPerInputImage: 0,
  freeInputImages: 0,
  outputPriceTiers: [],
}

const fiveFive: CloudPricingModel = {
  costPerImage: 0.23,
  costPerInputImage: 0.05,
  freeInputImages: 0,
  outputPriceTiers: [
    { max_pixels: 2_610_000, price_cny: 0.13 },
    { max_pixels: 4_630_000, price_cny: 0.23 },
    { max_pixels: 8_300_000, price_cny: 0.52 },
  ],
}

const pro: CloudPricingModel = {
  costPerImage: 0.6,
  costPerInputImage: 0.02,
  freeInputImages: 1,
  outputPriceTiers: [
    { max_pixels: 2_610_000, price_cny: 0.3 },
    { max_pixels: 4_630_000, price_cny: 0.6 },
  ],
}

describe('cloudOutputPrice', () => {
  it('按输出尺寸取像素档位，超出最大档时用最高档兜底', () => {
    expect(cloudOutputPrice(fiveFive, '1024x1024')).toBe(0.13)
    expect(cloudOutputPrice(fiveFive, '1536x2048')).toBe(0.23)
    expect(cloudOutputPrice(fiveFive, '2048x2048')).toBe(0.23)
    expect(cloudOutputPrice({ ...fiveFive, outputPriceTiers: [] }, '1536x2048')).toBe(0.23)
  })

  it('忽略非法档位并回退默认输出价', () => {
    const model: CloudPricingModel = {
      ...flash,
      outputPriceTiers: [{ max_pixels: 0, price_cny: 0.1 }],
    }
    expect(cloudOutputPrice(model, '1024x1024')).toBe(0.12)
    expect(cloudOutputPrice(flash, 'bad-size')).toBe(0.12)
  })
})

describe('estimateCloudCost', () => {
  it('5.0 Flash：输入图免费，只收输出图；多姿态按请求次数累计', () => {
    expect(estimateCloudCost(flash, { inputImages: 10, size: '1536x2048', requests: 2 })).toEqual({
      inputImages: 10,
      billableInputImages: 0,
      freeInputImages: 0,
      inputUnitPrice: 0,
      inputCost: 0,
      outputUnitPrice: 0.12,
      outputCost: 0.12,
      requestCost: 0.12,
      requests: 2,
      totalCost: 0.24,
    })
  })

  it('Seedream 5.5：每张素材图和姿态图都收费，输出按尺寸档位', () => {
    const estimate = estimateCloudCost(fiveFive, {
      inputImages: 3,
      size: '1024x1024',
      requests: 2,
    })
    expect(estimate).toMatchObject({
      inputImages: 3,
      billableInputImages: 3,
      inputCost: 0.15,
      outputCost: 0.13,
      requestCost: 0.28,
      requests: 2,
      totalCost: 0.56,
    })
  })

  it('Seedream 5.0 Pro：首张输入免费，第 2 张起按张收费', () => {
    const estimate = estimateCloudCost(pro, {
      inputImages: 3,
      size: '1536x2048',
      requests: 1,
    })
    expect(estimate).toMatchObject({
      billableInputImages: 2,
      inputCost: 0.04,
      outputCost: 0.6,
      requestCost: 0.64,
      totalCost: 0.64,
    })
  })

  it('缺少价格/模型时返回 null，不伪造 ¥0 预估', () => {
    expect(estimateCloudCost(null, { inputImages: 2, size: '1024x1024', requests: 1 })).toBeNull()
    expect(
      estimateCloudCost(
        { ...flash, costPerImage: 0 },
        { inputImages: 2, size: '1024x1024', requests: 1 },
      ),
    ).toBeNull()
  })
})
