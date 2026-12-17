"""出图档位定义（纯数据：不依赖 httpx / pydantic，命令行工具也能直接用）。

单独拆出来而不是留在 ``probe.py``：probe 要连 ComfyUI、要读 ``Settings``，而
「启动 ComfyUI 后独立出图」的命令行工具（``backend/scripts/generate_image.py``）
只需要这张表。放这里两边共用一份，避免档位参数（steps/cfg/尺寸上限/权重覆盖）
出现「网页是一套、命令行是另一套」的漂移。

字段含义：

- ``workflow``：模板名（对应 ``workflows/<name>.json``）
- ``vram_gib``：出图所需显存（**取实测/保守峰值**，不动态算 —— 算不准还不如早判）
- ``defaults``：前端/命令行填默认值用
- ``files``：覆盖模板里的模型文件名（同一套图结构换权重时用，见
  :func:`app.services.comfyui.workflow.apply_file_overrides`）
- ``uncensored``：无内容安全过滤的权重。前端据此打「未审查」标记并给出警示，
  **不是**装饰字段 —— 换掉它等于换掉一道风险边界，必须能一眼看出来
- ``notice``：交给前端展示的风险说明（文案随模型走，不写死在前端）
"""

MODEL_SPECS: dict[str, dict] = {
    "z_image_int8": {
        "label": "Z-Image-Turbo int8（快，1024² 约 6 秒）",
        "workflow": "z_image_t2i",
        "kind": "t2i",
        "vram_gib": 15.0,
        "defaults": {
            "width": 1024,
            "height": 1024,
            "steps": 8,
            "cfg": 1.0,
            "sampler": "res_multistep",
            "scheduler": "simple",
            "shift": 3.0,
        },
        "max_pixels": 1328 * 1328,
    },
    "qwen_2_1_i2i": {
        "label": "Qwen-Image 2.1（参考图改款，1024² 约 20~45 秒）",
        "workflow": "qwen_edit",
        "kind": "i2i",
        "vram_gib": 14.5,
        "max_refs": 10,
        "defaults": {
            "width": 1024,
            "height": 1024,
            "steps": 25,
            "cfg": 1.0,
            "sampler": "euler",
            "scheduler": "simple",
            "shift": 3.0,
        },
        # Qwen-Image 2.1 在 16 GB 上 1024² 已是上限（权重 13.6 GiB + 激活）
        "max_pixels": 1024 * 1024,
    },
    "qwen_2_1_uc_i2i": {
        "label": "Qwen-Image 2.1 未审查版（参考图改款，1024² 约 20~45 秒）",
        # 与标准版共用同一份模板：只有 UNET 权重不同，其余节点结构完全一致
        "workflow": "qwen_edit",
        "kind": "i2i",
        "vram_gib": 14.5,
        "max_refs": 10,
        "uncensored": True,
        "notice": (
            "该档位使用无内容审查的权重：没有安全过滤，提示词不会被拦截、出图不会被"
            "打码或模糊。生成结果只取决于你输入的描述，请自行把握尺度。"
        ),
        "files": {"unet_name": "qwen-image-2.1-UC-int8_convrot.safetensors"},
        "defaults": {
            "width": 1024,
            "height": 1024,
            "steps": 25,
            "cfg": 1.0,
            "sampler": "euler",
            "scheduler": "simple",
            "shift": 3.0,
        },
        "max_pixels": 1024 * 1024,
    },
    # ── 云端档位：豆包 Seedream 系列（火山引擎方舟）──
    # 仅当 ARK_ENABLED=true 且 ARK_API_KEY 非空时才会出现在 /api/generate/models；
    # 默认关闭：素材图 + 姿态图会上传到云端，属于隐私边界变更（见接入方案 §7.2）。
    # 同一套 images/generations 接口，按 model_id 切换方舟模型；价格为 2026-12-17
    # 核对火山方舟刊例的估算值，实际以方舟账单为准：
    #   单次请求 = Σ(输入图张数 × 输入图单价) + Σ(输出图张数 × 输出图单价)
    # - 5.5：输入 0.05/张；输出按像素档 0.13 / 0.23 / 0.52 元/张；
    # - 5.0 Pro：首张输入免费、第 2 张起 0.02/张；输出 0.30 / 0.60 元/张；
    # - 5.0 Flash / 5.0 Lite / 4.5：输入免费；输出分别 0.12 / 0.22 / 0.25 元/张。
    # 多张素材图与姿态图都算输入图；多姿态提交是多次请求，输入图费用会按次重复。
    # max_refs=9：最多 9 张人物参考 + 1 张姿态图 = 10 张输入图（已实测 8 张输入可用）。
    "seedream_5_5": {
        "label": "Doubao-Seedream-5.5",
        "short_label": "Seedream 5.5",
        "description": "编辑更稳、成图更真、文字更准，支持透明背景与可编辑图层",
        "badge": "最新",
        "model_id": "doubao-seedream-5-5-261028",
        "provider": "ark",
        "kind": "i2i",
        "vram_gib": 0,
        "max_refs": 9,
        "max_poses": 10,
        "defaults": {
            "width": 1536,
            "height": 2048,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
        },
        "cost_per_image_cny": 0.23,
        "cost_per_input_image_cny": 0.05,
        "free_input_images": 0,
        "output_price_tiers": [
            {"max_pixels": 2_610_000, "price_cny": 0.13},
            {"max_pixels": 4_630_000, "price_cny": 0.23},
            {"max_pixels": 8_300_000, "price_cny": 0.52},
        ],
        "supports_seed": False,
        "supports_negative": False,
        "requires_upload": True,
    },
    "seedream_5_0_flash": {
        "label": "Doubao-Seedream-5.0-flash",
        "short_label": "Seedream 5.0 Flash",
        "description": "快速图像创作，精准编辑，图层拆分与透明背景",
        "model_id": "doubao-seedream-5-0-flash-260915",
        "provider": "ark",
        "kind": "i2i",
        "vram_gib": 0,
        "max_refs": 9,
        "max_poses": 10,
        "defaults": {
            "width": 1536,
            "height": 2048,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
        },
        "cost_per_image_cny": 0.12,
        "cost_per_input_image_cny": 0.0,
        "free_input_images": 0,
        "supports_seed": False,
        "supports_negative": False,
        "requires_upload": True,
    },
    "seedream_5_0_pro": {
        "label": "Doubao-Seedream-5.0-pro",
        "short_label": "Seedream 5.0 Pro",
        "description": "精准图像编辑，解锁图层自由",
        "model_id": "doubao-seedream-5-0-pro-260628",
        "provider": "ark",
        "kind": "i2i",
        "vram_gib": 0,
        "max_refs": 9,
        "max_poses": 10,
        "defaults": {
            "width": 1536,
            "height": 2048,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
        },
        "cost_per_image_cny": 0.60,
        "cost_per_input_image_cny": 0.02,
        "free_input_images": 1,
        "output_price_tiers": [
            {"max_pixels": 2_610_000, "price_cny": 0.30},
            {"max_pixels": 4_630_000, "price_cny": 0.60},
        ],
        "supports_seed": False,
        "supports_negative": False,
        "requires_upload": True,
    },
    "seedream_5_0_lite": {
        "label": "Doubao-Seedream-5.0-lite",
        "short_label": "Seedream 5.0 Lite",
        "description": "更智能可控创作，实时检索，更强一致性保持",
        # 方舟模型广场的 lite 入口当前使用该 ID；部分旧文档也接受带 -lite- 的别名。
        "model_id": "doubao-seedream-5-0-260128",
        "provider": "ark",
        "kind": "i2i",
        "vram_gib": 0,
        "max_refs": 9,
        "max_poses": 10,
        "defaults": {
            "width": 1536,
            "height": 2048,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
        },
        "cost_per_image_cny": 0.22,
        "cost_per_input_image_cny": 0.0,
        "free_input_images": 0,
        "supports_seed": False,
        "supports_negative": False,
        "requires_upload": True,
    },
    "seedream_4_5": {
        "label": "Doubao-Seedream-4.5",
        "short_label": "Seedream 4.5",
        "description": "多图稳定融合，超强编辑一致性，4K 超高清",
        "model_id": "doubao-seedream-4-5-251128",
        "provider": "ark",
        "kind": "i2i",
        "vram_gib": 0,
        "max_refs": 9,
        "max_poses": 10,
        "defaults": {
            "width": 1536,
            "height": 2048,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
        },
        "cost_per_image_cny": 0.25,
        "cost_per_input_image_cny": 0.0,
        "free_input_images": 0,
        "supports_seed": False,
        "supports_negative": False,
        "requires_upload": True,
    },
}

_ARK_MODEL_NOTICE = (
    "云端模型需在火山方舟账户中开通；页面「已配置」只代表本机 Ark 开关和 Key 已设置，"
    "实际可用性以方舟控制台与调用结果为准。"
)
for _ark_key, _ark_spec in MODEL_SPECS.items():
    if str(_ark_spec.get("provider") or "comfyui") == "ark":
        _ark_spec.setdefault("notice", _ARK_MODEL_NOTICE)


def ark_output_price_cny(spec: dict, *, width: int, height: int) -> float:
    """云端输出图单价：优先按实际像素落在的官方档位取值。

    未配置像素档位的模型（5.0 Flash / Lite / 4.5）直接用 ``cost_per_image_cny``；
    配置了档位但像素超出最大档时按最大档兜底，避免返回 None 让费用静默丢失。
    """
    tiers = spec.get("output_price_tiers") or []
    if tiers:
        pixels = max(0, int(width)) * max(0, int(height))
        ordered = sorted(tiers, key=lambda tier: int(tier.get("max_pixels") or 0))
        for tier in ordered:
            if pixels <= int(tier.get("max_pixels") or 0):
                return float(tier.get("price_cny") or 0.0)
        return float(ordered[-1].get("price_cny") or 0.0)
    return float(spec.get("cost_per_image_cny") or 0.0)


def estimate_ark_cost(
    spec: dict,
    *,
    input_images: int,
    width: int,
    height: int,
) -> dict:
    """估算**一次云端请求**的费用明细（一个姿态 = 一次请求）。

    多张素材图与姿态图都是输入图；部分模型首张输入免费，其余按张计费。
    输出图在当前业务里固定 1 张，按实际像素档位取输出单价。
    """
    count = max(0, int(input_images))
    input_unit = float(spec.get("cost_per_input_image_cny") or 0.0)
    free_inputs = max(0, int(spec.get("free_input_images") or 0))
    billable_inputs = max(0, count - free_inputs) if input_unit > 0 else 0
    input_cost = round(billable_inputs * input_unit, 4)
    output_unit = ark_output_price_cny(spec, width=width, height=height)
    output_cost = round(output_unit, 4)
    return {
        "input_images": count,
        "billable_input_images": billable_inputs,
        "free_input_images": free_inputs,
        "input_unit_price_cny": input_unit,
        "input_cost_cny": input_cost,
        "output_unit_price_cny": output_unit,
        "output_images": 1,
        "output_cost_cny": output_cost,
        "total_cost_cny": round(input_cost + output_cost, 4),
    }


"""参数硬上限（服务端校验，不信任前端；命令行工具同样受它约束）。

依据是 16 GB 显存的实测：Z-Image int8 在 2560×1440 峰值已达 15.2 GiB，
再往上必然 OOM；张数限制 4 是为了别让一个任务长时间占着 GPU 互斥组。
"""

MAX_PIXELS = 1328 * 1328
MAX_COUNT = 4
MAX_STEPS = 30
MIN_STEPS = 1
