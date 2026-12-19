"""博主穿搭 → 服饰鞋履单品提取：小样本对比实验脚本（阶段 0，不写产品库）。

比较两条路线（可选第三条云端路线不在本脚本内）：
- A 像素级抠图：SegFormer-B2 clothes（transformers，本地缓存权重）语义分割 → 类别 mask
  → 连通域 / bbox → 透明 PNG + 白底预览；
- B 本地生成式重绘：ComfyUI Qwen-Image 2.1 i2i（qwen_edit 工作流，1 张参考图 + prompt）
  → 每个目标单品出一张白底平铺商品图候选。

只读方式从本地 SQLite 查素材路径，不写数据库、不修改素材；所有产物落在
``storage/poc/garment_extract/``（默认）下，供人工评分与实验报告引用。

用法（仓库根目录）：
    python scripts/oneoff/garment_extract_experiment.py --stage seg
    python scripts/oneoff/garment_extract_experiment.py --stage redraw
    python scripts/oneoff/garment_extract_experiment.py --stage sheet
    python scripts/oneoff/garment_extract_experiment.py --stage all

前置：``--stage redraw`` 需要 ComfyUI 已启动（默认 127.0.0.1:8188），且显存足够
（Qwen-Image 2.1 约需 14.5 GiB；如 Ollama 有模型驻留，先确保其已卸载）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import settings

SEG_MODEL_NAME = "mattmdjaga/segformer_b2_clothes"
DEFAULT_OUT = Path(settings.storage_root) / "poc" / "garment_extract"

# 小样本：10 张博主全身图（质量 approved，来自最新成功分析日志的 items），每张取 1~4 个目标单品。
# fields: id / targets[{idx, type, group, color, features}]
SAMPLES: list[dict[str, Any]] = [
    {
        "id": "ec7fd940-0f04-4e7e-a7db-ebcd09f7a88e",
        "tag": "JK制服多件",
        "targets": [
            {"idx": 1, "type": "白色制服衬衫", "group": "upper", "color": "白色", "features": ["制服", "短袖"]},
            {"idx": 2, "type": "藏青格纹百褶短裙", "group": "skirt", "color": "藏青", "features": ["格纹", "百褶"]},
            {"idx": 3, "type": "黑色乐福鞋", "group": "shoes", "color": "黑色", "features": ["乐福鞋"]},
        ],
    },
    {
        "id": "e84cf15b-b049-4ea6-be0c-848f9304b153",
        "tag": "粉色连衣裙+开衫",
        "targets": [
            {"idx": 1, "type": "粉色吊带连衣裙", "group": "dress", "color": "粉色", "features": ["吊带"]},
            {"idx": 2, "type": "白色针织开衫", "group": "upper", "color": "白色", "features": ["针织", "开衫"]},
            {"idx": 3, "type": "白色玛丽珍鞋", "group": "shoes", "color": "白色", "features": ["玛丽珍"]},
        ],
    },
    {
        "id": "e9192924-35fc-45f0-9a0f-a6294ba93120",
        "tag": "白色连帽外套",
        "targets": [
            {"idx": 1, "type": "白色连帽外套", "group": "upper", "color": "白色", "features": ["连帽"]},
            {"idx": 2, "type": "黑色短裙", "group": "skirt", "color": "黑色", "features": ["短裙"]},
            {"idx": 3, "type": "白色运动鞋", "group": "shoes", "color": "白色", "features": ["运动鞋"]},
        ],
    },
    {
        "id": "d70411fd-1e05-45af-b42b-be57bf9586ae",
        "tag": "黑色长款皮衣",
        "targets": [
            {"idx": 1, "type": "黑色长款皮衣", "group": "upper", "color": "黑色", "features": ["长款", "皮衣"]},
            {"idx": 2, "type": "黑色短裙", "group": "skirt", "color": "黑色", "features": ["短裙"]},
            {"idx": 3, "type": "黑色漆皮尖头细跟高跟鞋", "group": "shoes", "color": "黑色", "features": ["漆皮", "细跟", "尖头"]},
        ],
    },
    {
        "id": "df97ce7c-4d80-4933-94cb-c431978fcb76",
        "tag": "酒红亮片短裙",
        "targets": [
            {"idx": 1, "type": "酒红亮片短裙", "group": "skirt", "color": "酒红", "features": ["亮片"]},
            {"idx": 2, "type": "黑色一字带高跟凉鞋", "group": "shoes", "color": "黑色", "features": ["一字带", "高跟凉鞋"]},
        ],
    },
    {
        "id": "da581788-d758-4eef-89ac-32d5d7687d58",
        "tag": "水手服+双肩包",
        "targets": [
            {"idx": 1, "type": "白底蓝格纹水手领短袖衬衫", "group": "upper", "color": "白底蓝格纹", "features": ["水手领", "短袖"]},
            {"idx": 2, "type": "蓝白格纹百褶短裙", "group": "skirt", "color": "蓝白", "features": ["格纹", "百褶"]},
            {"idx": 3, "type": "黑色圆头平底皮鞋", "group": "shoes", "color": "黑色", "features": ["圆头", "平底"]},
            {"idx": 4, "type": "蓝色双肩背包", "group": "bag", "color": "蓝色", "features": ["双肩包"]},
        ],
    },
    {
        "id": "e62e90fe-6b80-488e-aa8b-545642b14224",
        "tag": "紫色蓬蓬裙+帽子",
        "targets": [
            {"idx": 1, "type": "紫色多层蓬蓬裙", "group": "skirt", "color": "紫色", "features": ["多层", "蓬蓬裙"]},
            {"idx": 2, "type": "白色荷叶边短袖上衣", "group": "upper", "color": "白色", "features": ["荷叶边", "短袖"]},
            {"idx": 3, "type": "紫色蕾丝边帽子", "group": "hat", "color": "紫色", "features": ["蕾丝边"]},
            {"idx": 4, "type": "透明高跟凉鞋", "group": "shoes", "color": "透明", "features": ["高跟凉鞋"]},
        ],
    },
    {
        "id": "d69cf478-7916-479c-b85b-a7be1a4ee9f1",
        "tag": "米色同色系（难例）",
        "targets": [
            {"idx": 1, "type": "米色针织开衫", "group": "upper", "color": "米色", "features": ["针织", "开衫"]},
            {"idx": 2, "type": "米色百褶短裙", "group": "skirt", "color": "米色", "features": ["百褶"]},
        ],
    },
    {
        "id": "d7562f27-8cc5-49c1-b3d9-b2f1c6c3cf5d",
        "tag": "白色羽绒服+紧身裤",
        "targets": [
            {"idx": 1, "type": "白色连帽羽绒服", "group": "upper", "color": "白色", "features": ["连帽", "羽绒"]},
            {"idx": 2, "type": "黑色紧身裤", "group": "pants", "color": "黑色", "features": ["紧身"]},
            {"idx": 3, "type": "白色厚底帆布鞋", "group": "shoes", "color": "白色", "features": ["厚底", "帆布"]},
        ],
    },
    {
        "id": "e2a22908-9a92-4045-85cb-d39ab9251f0e",
        "tag": "水手服+高跟鞋",
        "targets": [
            {"idx": 1, "type": "藏青水手服", "group": "upper", "color": "藏青", "features": ["水手服"]},
            {"idx": 2, "type": "藏青格纹百褶短裙", "group": "skirt", "color": "藏青", "features": ["格纹", "百褶"]},
            {"idx": 3, "type": "黑色尖头细跟高跟鞋", "group": "shoes", "color": "黑色", "features": ["尖头", "细跟"]},
        ],
    },
]

# SegFormer-ATR 类别名 → 实验分组（鞋左右脚合并为 shoes）
GROUP_CLASSES: dict[str, list[str]] = {
    "upper": ["Upper-clothes"],
    "skirt": ["Skirt"],
    "pants": ["Pants"],
    "dress": ["Dress"],
    "shoes": ["Left-shoe", "Right-shoe"],
    "bag": ["Bag"],
    "hat": ["Hat"],
    "sunglasses": ["Sunglasses"],
    "belt": ["Belt"],
    "scarf": ["Scarf"],
}
GROUP_LABELS = {
    "upper": "upper",
    "skirt": "skirt",
    "pants": "pants",
    "dress": "dress",
    "shoes": "shoes",
    "bag": "bag",
    "hat": "hat",
    "sunglasses": "sunglasses",
    "belt": "belt",
    "scarf": "scarf",
}

REDRAW_PROMPT = (
    "从图1中单独提取人物所穿的「{type}」（颜色：{color}；特征：{features}），"
    "只保留这一件单品，其余人物身体、其他衣物、配饰与背景全部移除。"
    "把该单品以白色纯色背景、正面平铺（flat lay）的商品摄影方式完整展示，"
    "构图居中、完整不裁切、无遮挡；严格保持原图的颜色、图案、材质、版型与细节不变，"
    "不要添加原图没有的装饰或文字，不要出现人物、模特、衣架或水印。"
)


def _load_paths_for_ids(ids: list[str]) -> dict[str, str]:
    """只读查询素材的 file_path（不写库）。"""
    db = Path(settings.db_file_path)
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        placeholders = ",".join("?" for _ in ids)
        rows = con.execute(
            f"select id, file_path from inspirations where id in ({placeholders})",
            ids,
        ).fetchall()
        return {str(i): str(p) for i, p in rows}
    finally:
        con.close()


def _build_prompt(target: dict[str, Any]) -> str:
    features = "、".join(target.get("features") or []) or "无"
    return REDRAW_PROMPT.format(
        type=target["type"],
        color=target.get("color") or "见原图",
        features=features,
    )


# ── 路线 A：SegFormer 人体解析分割 ─────────────────────────────────────────


def load_seg_model() -> tuple[Any, dict[int, str], int]:
    """加载 SegFormer clothes 模型到可用设备，返回 (model, id2label, device)。

    不依赖 torchvision 的 AutoImageProcessor：预处理在 :func:`_preprocess_image` 里手写。
    """
    import torch
    from transformers import SegformerForSemanticSegmentation

    model = SegformerForSemanticSegmentation.from_pretrained(SEG_MODEL_NAME)
    model.eval()
    device = 0 if torch.cuda.is_available() else -1
    if device >= 0:
        model = model.to("cuda")
    id2label = {int(k): str(v) for k, v in model.config.id2label.items()}
    return model, id2label, device


def _preprocess_image(image: Any, device: int) -> Any:
    """PIL → 512×512 ImageNet 归一化的 NCHW tensor（与 SegformerImageProcessor 默认一致）。"""
    import numpy as np
    import torch
    from PIL import Image

    resized = image.convert("RGB").resize((512, 512), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = (arr - mean) / std
    tensor = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0)
    if device >= 0:
        tensor = tensor.to("cuda")
    return tensor


def _segment_full_res(model: Any, image: Any, device: int) -> Any:
    """对整张图做语义分割，返回原图分辨率的类别索引图（H, W，long tensor CPU）。"""
    import torch
    import torch.nn.functional as F

    width, height = image.size
    pixel_values = _preprocess_image(image, device)
    with torch.no_grad():
        logits = model(pixel_values=pixel_values).logits
        upsampled = F.interpolate(
            logits.float(), size=(height, width), mode="bilinear", align_corners=False
        )
        return upsampled.argmax(dim=1)[0].cpu()


def _extract_mask_candidate(
    image: Any,
    pred: Any,
    class_ids: list[int],
    out_prefix: Path,
) -> dict[str, Any]:
    """按给定类别 ID 集合提取单品候选：连通域过滤 → bbox → RGBA / 白底图。"""
    import cv2
    import numpy as np
    from PIL import Image

    rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    pred_np = pred.numpy()
    mask = np.isin(pred_np, class_ids).astype(np.uint8)
    total = height * width
    area = int(mask.sum())
    result: dict[str, Any] = {"area_ratio": round(area / total, 5)}

    if area == 0:
        result.update(status="empty_mask")
        return result

    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    min_area = max(300, int(total * 0.001))
    comps = [
        (int(stats[i, cv2.CC_STAT_AREA]), i)
        for i in range(1, num)
        if int(stats[i, cv2.CC_STAT_AREA]) >= min_area
    ]
    if not comps:
        result.update(status="mask_too_small", component_area=max(
            [int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, num)] or [0]
        ))
        return result

    comps.sort(reverse=True)
    kept_ids = [i for _, i in comps[:4]]  # 大件最多保留 4 个连通域
    kept = np.isin(labels, kept_ids)
    ys, xs = np.where(kept)
    if ys.size == 0:
        result.update(status="empty_mask")
        return result

    y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
    pad = max(8, int(max(y1 - y0, x1 - x0) * 0.04))
    y0, y1 = max(0, y0 - pad), min(height, y1 + pad)
    x0, x1 = max(0, x0 - pad), min(width, x1 + pad)

    alpha = (kept[y0:y1, x0:x1] * 255).astype(np.uint8)
    crop_rgb = rgb[y0:y1, x0:x1]
    rgba = np.dstack([crop_rgb, alpha])
    rgba_img = Image.fromarray(rgba, mode="RGBA")
    rgba_path = out_prefix.with_name(out_prefix.name + "_rgba.png")
    rgba_img.save(rgba_path)

    white = Image.new("RGB", rgba_img.size, (255, 255, 255))
    white.paste(rgba_img, mask=rgba_img.getchannel("A"))
    white_path = out_prefix.with_name(out_prefix.name + "_white.png")
    white.save(white_path)

    # 在原图副本上画 bbox，便于对比拼图
    bbox_img = image.convert("RGB").copy()
    bbox_img.thumbnail((900, 1200))
    sx, sy = bbox_img.size[0] / width, bbox_img.size[1] / height
    from PIL import ImageDraw

    draw = ImageDraw.Draw(bbox_img)
    draw.rectangle(
        [int(x0 * sx), int(y0 * sy), int(x1 * sx), int(y1 * sy)],
        outline=(255, 40, 40),
        width=3,
    )
    bbox_path = out_prefix.with_name(out_prefix.name + "_bbox.jpg")
    bbox_img.save(bbox_path, quality=92)

    result.update(
        status="ok",
        components=len(kept_ids),
        component_area=int(kept.sum()),
        bbox=[x0, y0, x1, y1],
        rgba_path=str(rgba_path),
        white_path=str(white_path),
        bbox_path=str(bbox_path),
    )
    return result


def run_seg_stage(out_dir: Path, limit: int | None) -> dict[str, Any]:
    """路线 A：对全部样本跑分割抠图，写 seg_results.json。"""
    from PIL import Image, ImageOps

    out_dir.mkdir(parents=True, exist_ok=True)
    paths = _load_paths_for_ids([s["id"] for s in SAMPLES])
    model, id2label, device = load_seg_model()
    name_to_id = {name: idx for idx, name in id2label.items()}
    results: dict[str, Any] = {
        "model": SEG_MODEL_NAME,
        "device": "cuda" if device >= 0 else "cpu",
        "preprocess": "resize 512x512 bilinear + ImageNet normalize; logits bilinear upsample to original",
        "samples": {},
    }
    done = 0
    for sample in SAMPLES:
        sid = sample["id"]
        file_path = paths.get(sid)
        if not file_path:
            results["samples"][sid] = {"error": "素材不存在于数据库"}
            continue
        source = Path(settings.storage_root) / file_path
        if not source.exists():
            results["samples"][sid] = {"error": f"文件缺失: {file_path}"}
            continue
        with Image.open(source) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
        t0 = time.perf_counter()
        pred = _segment_full_res(model, image, device)
        seg_sec = round(time.perf_counter() - t0, 2)
        image_size = list(image.size)
        # 全图类别面积分布（诊断「某品类没抠出来」是模型判成了别的类，还是根本没识别到）
        total_px = max(1, int(pred.numel()))
        dist_counts = pred.reshape(-1).bincount(minlength=len(id2label)).tolist()
        class_ratio = {
            id2label[idx]: round(cnt / total_px, 4)
            for idx, cnt in enumerate(dist_counts)
            if idx in id2label and cnt / total_px >= 0.003
        }
        orig_thumb = out_dir / "seg" / f"{sid[:8]}_orig.jpg"
        orig_thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb = image.copy()
        thumb.thumbnail((900, 1200))
        thumb.save(orig_thumb, quality=90)
        sample_out: dict[str, Any] = {
            "source": file_path,
            "tag": sample["tag"],
            "image_size": image_size,
            "seg_sec": seg_sec,
            "class_area_ratio": dict(sorted(class_ratio.items(), key=lambda kv: -kv[1])),
            "orig_thumb": str(orig_thumb),
            "targets": [],
        }
        for target in sample["targets"]:
            if limit is not None and done >= limit:
                break
            group = target["group"]
            class_ids = [name_to_id[c] for c in GROUP_CLASSES.get(group, []) if c in name_to_id]
            prefix = out_dir / "seg" / f"{sid[:8]}_{target['idx']:02d}"
            prefix.parent.mkdir(parents=True, exist_ok=True)
            t1 = time.perf_counter()
            info = _extract_mask_candidate(image, pred, class_ids, prefix)
            info.update(
                idx=target["idx"],
                type=target["type"],
                group=group,
                color=target.get("color"),
                extract_sec=round(time.perf_counter() - t1, 2),
            )
            sample_out["targets"].append(info)
            done += 1
        results["samples"][sid] = sample_out
        print(
            f"[seg] {sample['tag']} ({image_size[0]}x{image_size[1]}) "
            f"seg={seg_sec}s targets={len(sample_out['targets'])}",
            flush=True,
        )
    (out_dir / "seg_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return results


# ── 路线 B：ComfyUI Qwen-Image 2.1 i2i 重绘 ───────────────────────────────


async def _run_redraw_async(out_dir: Path, limit: int | None, seed: int) -> dict[str, Any]:
    from app.services.comfyui import workflow as wf
    from app.services.comfyui.client import ComfyUIClient
    from app.services.comfyui.models import MODEL_SPECS

    out_dir.mkdir(parents=True, exist_ok=True)
    redraw_dir = out_dir / "redraw"
    redraw_dir.mkdir(parents=True, exist_ok=True)
    paths = _load_paths_for_ids([s["id"] for s in SAMPLES])
    spec = MODEL_SPECS["qwen_2_1_i2i"]
    defaults = spec["defaults"]
    template, digest = wf.load_template(spec["workflow"])
    client = ComfyUIClient(settings.comfyui_base_url, timeout=settings.comfyui_timeout)
    results_path = out_dir / "redraw_results.json"
    results: dict[str, Any] = {
        "model_key": "qwen_2_1_i2i",
        "workflow": spec["workflow"],
        "workflow_hash": digest,
        "params": {
            "resolution": defaults["width"],
            "steps": defaults["steps"],
            "cfg": defaults["cfg"],
            "sampler": defaults["sampler"],
            "scheduler": defaults["scheduler"],
            "seed": seed,
        },
        "samples": {},
    }
    done = 0
    try:
        for sample in SAMPLES:
            sid = sample["id"]
            file_path = paths.get(sid)
            if not file_path:
                results["samples"][sid] = {"error": "素材不存在于数据库"}
                continue
            source = Path(settings.storage_root) / file_path
            if not source.exists():
                results["samples"][sid] = {"error": f"文件缺失: {file_path}"}
                continue
            uploaded = await client.upload_image(
                source.read_bytes(), f"garment_exp_{sid[:8]}{source.suffix.lower() or '.png'}"
            )
            sample_out: dict[str, Any] = {"source": file_path, "tag": sample["tag"], "targets": []}
            for target in sample["targets"]:
                if limit is not None and done >= limit:
                    break
                prompt = _build_prompt(target)
                target_path = redraw_dir / f"{sid[:8]}_{target['idx']:02d}.png"
                t0 = time.perf_counter()
                outcome: dict[str, Any] = {
                    "idx": target["idx"],
                    "type": target["type"],
                    "group": target["group"],
                    "prompt": prompt,
                }
                try:
                    workflow = wf.build_edit_workflow(
                        template,
                        reference_names=[uploaded],
                        PROMPT=prompt,
                        NEGATIVE="人物，模特，人台，衣架，水印，文字，多余配饰，背景杂物，多个单品",
                        SEED=seed,
                        STEPS=int(defaults["steps"]),
                        CFG=float(defaults["cfg"]),
                        SAMPLER=str(defaults["sampler"]),
                        SCHEDULER=str(defaults["scheduler"]),
                        RESOLUTION=int(defaults["width"]),
                        PREFIX=f"garment_exp_{sid[:8]}_{target['idx']:02d}",
                    )
                    prompt_id = await client.submit(workflow)
                    entry = await client.wait_for_prompt(
                        prompt_id, timeout=settings.image_gen_timeout
                    )
                    image_info = None
                    for output in (entry.get("outputs") or {}).values():
                        imgs = output.get("images") or []
                        if imgs:
                            image_info = imgs[0]
                            break
                    if image_info is None:
                        raise RuntimeError("ComfyUI 未返回输出图")
                    data = await client.fetch_image(
                        image_info.get("filename") or "", image_info.get("subfolder") or ""
                    )
                    target_path.write_bytes(data)
                    outcome.update(
                        status="ok",
                        output_path=str(target_path),
                        elapsed_sec=round(time.perf_counter() - t0, 2),
                    )
                except Exception as exc:  # noqa: BLE001 —— 实验脚本逐样本记录失败即可
                    outcome.update(
                        status="error",
                        error=str(exc)[:500],
                        elapsed_sec=round(time.perf_counter() - t0, 2),
                    )
                sample_out["targets"].append(outcome)
                done += 1
                print(
                    f"[redraw] {sample['tag']} #{target['idx']} {target['type']} "
                    f"-> {outcome['status']} {outcome.get('elapsed_sec')}s",
                    flush=True,
                )
                results_path.write_text(
                    json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            results["samples"][sid] = sample_out
    finally:
        await client.aclose()
    results_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return results


def run_redraw_stage(out_dir: Path, limit: int | None, seed: int) -> dict[str, Any]:
    return asyncio.run(_run_redraw_async(out_dir, limit, seed))


# ── 对比拼图 ────────────────────────────────────────────────────────────


def _font(size: int) -> Any:
    from PIL import ImageFont

    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                pass
    return ImageFont.load_default()


def _fit_height(image: Any, height: int) -> Any:
    from PIL import Image

    w, h = image.size
    new_w = max(1, int(w * height / max(1, h)))
    return image.resize((new_w, height), Image.Resampling.LANCZOS)


def _white_to_rgb(path: Path) -> Any:
    """把透明 PNG 合成到浅灰棋盘格上便于肉眼检查边缘。"""
    from PIL import Image

    img = Image.open(path).convert("RGBA")
    bg = Image.new("RGB", img.size, (245, 245, 245))
    # 10px 浅灰格子
    from PIL import ImageDraw

    draw = ImageDraw.Draw(bg)
    for y in range(0, img.size[1], 16):
        for x in range(0, img.size[0], 16):
            if (x // 16 + y // 16) % 2 == 0:
                draw.rectangle([x, y, x + 15, y + 15], fill=(232, 232, 232))
    bg.paste(img, mask=img.getchannel("A"))
    return bg


def run_sheet_stage(out_dir: Path, rows_per_page: int = 10) -> list[str]:
    """生成对比拼图：列 = 原图（bbox 标注） | A 像素抠图 | B i2i 重绘（若存在）。"""
    from PIL import Image, ImageDraw

    seg_path = out_dir / "seg_results.json"
    if not seg_path.exists():
        raise FileNotFoundError(f"缺少 {seg_path}，请先跑 --stage seg")
    seg: dict[str, Any] = json.loads(seg_path.read_text(encoding="utf-8"))
    redraw: dict[str, Any] = {}
    redraw_path = out_dir / "redraw_results.json"
    if redraw_path.exists():
        redraw = json.loads(redraw_path.read_text(encoding="utf-8"))
    redraw_index: dict[tuple[str, int], dict[str, Any]] = {}
    for sid, sample in (redraw.get("samples") or {}).items():
        for t in sample.get("targets") or []:
            redraw_index[(sid, int(t["idx"]))] = t

    cell_h = 300
    cells: list[tuple[str, list[Any]]] = []
    for sample in SAMPLES:
        sid = sample["id"]
        seg_sample = (seg.get("samples") or {}).get(sid) or {}
        for t in seg_sample.get("targets") or []:
            label = (
                f"{sample['tag']} | {t['type']} [{t['group']}] "
                f"seg={t.get('status')} area={t.get('area_ratio')}"
            )
            imgs = []
            bbox_path = t.get("bbox_path")
            if bbox_path and Path(bbox_path).exists():
                imgs.append(("原图+bbox", _fit_height(Image.open(bbox_path).convert("RGB"), cell_h)))
            elif seg_sample.get("orig_thumb") and Path(seg_sample["orig_thumb"]).exists():
                imgs.append(("原图(未检出)", _fit_height(Image.open(seg_sample["orig_thumb"]).convert("RGB"), cell_h)))
            rgba_path = t.get("rgba_path")
            if rgba_path and Path(rgba_path).exists():
                imgs.append(("A 分割抠图", _fit_height(_white_to_rgb(Path(rgba_path)), cell_h)))
            r = redraw_index.get((sid, int(t["idx"])))
            if r and r.get("output_path") and Path(r["output_path"]).exists():
                imgs.append(("B 本地重绘", _fit_height(Image.open(r["output_path"]).convert("RGB"), cell_h)))
            elif r:
                ph = Image.new("RGB", (cell_h, cell_h), (250, 235, 235))
                ImageDraw.Draw(ph).text((10, 10), f"B failed: {r.get('status')}", font=_font(16), fill=(160, 30, 30))
                imgs.append(("B 本地重绘", ph))
            cells.append((label, imgs))

    if not cells:
        raise RuntimeError("没有可绘制的样本结果")
    font = _font(18)
    pages: list[str] = []
    for page_idx in range(0, len(cells), rows_per_page):
        page_cells = cells[page_idx:page_idx + rows_per_page]
        width = 1400
        row_h = cell_h + 34
        sheet = Image.new("RGB", (width, row_h * len(page_cells)), (255, 255, 255))
        draw = ImageDraw.Draw(sheet)
        for r_i, (label, imgs) in enumerate(page_cells):
            y = r_i * row_h
            draw.text((8, y + 4), label, font=font, fill=(20, 20, 20))
            x = 8
            for _caption, img in imgs:
                sheet.paste(img, (x, y + 30))
                x += max(img.size[0], 120) + 12
        page_path = out_dir / f"contact_sheet_{page_idx // rows_per_page + 1}.jpg"
        sheet.save(page_path, quality=90)
        pages.append(str(page_path))
    print("\n".join(pages))
    return pages


# ── CLI 入口 ────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(description="博主穿搭服饰鞋履单品提取小样本对比实验")
    parser.add_argument(
        "--stage",
        choices=["seg", "redraw", "sheet", "all"],
        default="all",
        help="执行阶段：seg=路线A分割抠图；redraw=路线B本地重绘；sheet=生成对比拼图；all=依次全跑",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="产物输出目录")
    parser.add_argument("--limit", type=int, default=None, help="最多处理的 (图, 单品) 样本数")
    parser.add_argument("--seed", type=int, default=12345, help="路线B重绘 seed")
    args = parser.parse_args()

    out_dir: Path = args.out
    if args.stage in ("seg", "all"):
        run_seg_stage(out_dir, args.limit)
    if args.stage in ("redraw", "all"):
        run_redraw_stage(out_dir, args.limit, args.seed)
    if args.stage in ("sheet", "all"):
        if (out_dir / "seg_results.json").exists():
            run_sheet_stage(out_dir)
        else:
            print("跳过拼图：尚无 seg_results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
