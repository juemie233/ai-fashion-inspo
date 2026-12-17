"""云端出图计费口径：输入图（多张也收费） + 输出图（按像素档位）。

与前端 ``web/src/utils/cloudPricing.ts`` 同一公式；这里锁住后端档位数据与
``estimate_ark_cost`` 的数值，避免页面估算和预算校验各算一套。
"""

from __future__ import annotations

from app.services.comfyui.models import MODEL_SPECS, estimate_ark_cost


def test_estimate_cost_flash_inputs_free():
    spec = MODEL_SPECS["seedream_5_0_flash"]
    cost = estimate_ark_cost(spec, input_images=3, width=1536, height=2048)
    assert cost["input_cost_cny"] == 0
    assert cost["output_cost_cny"] == 0.12
    assert cost["total_cost_cny"] == 0.12


def test_estimate_cost_5_5_charges_all_inputs_and_uses_pixel_tier():
    spec = MODEL_SPECS["seedream_5_5"]
    small = estimate_ark_cost(spec, input_images=3, width=1024, height=1024)
    assert small["billable_input_images"] == 3
    assert small["input_cost_cny"] == 0.15
    assert small["output_cost_cny"] == 0.13
    assert small["total_cost_cny"] == 0.28

    large = estimate_ark_cost(spec, input_images=3, width=1536, height=2048)
    assert large["input_cost_cny"] == 0.15
    assert large["output_cost_cny"] == 0.23
    assert large["total_cost_cny"] == 0.38


def test_estimate_cost_5_0_pro_first_input_free_then_per_image():
    spec = MODEL_SPECS["seedream_5_0_pro"]
    two_images = estimate_ark_cost(spec, input_images=2, width=1536, height=2048)
    assert two_images["billable_input_images"] == 1
    assert two_images["input_cost_cny"] == 0.02
    assert two_images["output_cost_cny"] == 0.60
    assert two_images["total_cost_cny"] == 0.62

    three_images = estimate_ark_cost(spec, input_images=3, width=1152, height=1536)
    assert three_images["billable_input_images"] == 2
    assert three_images["input_cost_cny"] == 0.04
    assert three_images["output_cost_cny"] == 0.30
    assert three_images["total_cost_cny"] == 0.34


def test_free_input_models_keep_official_output_prices():
    assert MODEL_SPECS["seedream_5_0_lite"]["cost_per_image_cny"] == 0.22
    assert MODEL_SPECS["seedream_4_5"]["cost_per_image_cny"] == 0.25
    assert MODEL_SPECS["seedream_5_0_flash"]["cost_per_image_cny"] == 0.12
