"""JK制服 / 学院风判定回归：普通衬衫+裙子不得误判 JK。

提示词收紧之外，解析与落库前还有确定性门控（`app/utils/style_rules.py`），
防止旧的自定义 Prompt 继续把学院风穿搭写成 JK制服。
"""

import json

from app.config import settings
from app.services.ai_parser import parse_analysis_response
from app.services.ai_tag_saver import iter_extracted_tags


def _styles(data: dict) -> list[str]:
    return [
        name
        for name, category, _conf in iter_extracted_tags(data)
        if category == "style"
    ]


def _parse(style: list[str], items: list[dict], design_detail: list[str] | None = None) -> dict:
    payload = {"style": style, "items": items, "design_detail": design_detail or []}
    return parse_analysis_response(json.dumps(payload, ensure_ascii=False))


def test_shirt_and_skirt_are_preppy_not_jk_in_parser():
    """旧 Prompt 把白衬衫+格纹百褶裙+领结/乐福鞋标成 JK 时，解析阶段纠正为学院风。"""
    data = _parse(
        ["JK制服", "甜美风"],
        [
            {"type": "白色衬衫", "color": "白色", "features": ["翻领", "纽扣"]},
            {"type": "藏青格纹百褶短裙", "color": "藏青", "features": ["格纹", "百褶"]},
            {"type": "黑色乐福鞋", "color": "黑色", "features": ["圆头"]},
        ],
    )

    assert "JK制服" not in data["style"]
    assert "学院风" in data["style"]
    assert "甜美风" in data["style"]


def test_cardigan_and_pleated_skirt_are_preppy_not_jk_in_tag_saver():
    """针织开衫+毛衣背心+百褶裙：普通学院风，落库标签也不含 JK制服。"""
    data = {
        "style": ["JK制服"],
        "items": [
            {"type": "灰色针织开衫", "color": "灰色", "features": ["V领"]},
            {"type": "米色毛衣背心", "color": "米色", "features": ["V领"]},
            {"type": "黑色百褶短裙", "color": "黑色", "features": ["百褶"]},
        ],
    }

    assert _styles(data) == ["学院风"]


def test_tie_or_bow_with_shirt_and_skirt_keeps_jk():
    """普通衬衫/开衫/背心/休闲西装 + 裙子，明确戴领结/领带时才是 JK。"""
    for top, accessory in [
        ("白色衬衫", "领结"),
        ("蓝白条纹衬衫", "领带"),
        ("灰色针织开衫", "领结"),
        ("米色毛衣背心", "领带"),
        ("黑色休闲西装", "领结"),
    ]:
        data = _parse(
            ["JK制服"],
            [
                {"type": top, "color": "白色", "features": []},
                {"type": "黑色百褶短裙", "color": "黑色", "features": ["百褶"]},
                {"type": f"红色{accessory}", "color": "红色", "features": [accessory]},
                {"type": "黑色乐福鞋", "color": "黑色", "features": ["圆头"]},
                {"type": "白色长袜", "color": "白色", "features": ["及膝"]},
            ],
        )
        assert "JK制服" in data["style"], (top, accessory)


def test_no_tie_with_shirt_and_pleated_skirt_is_preppy():
    """衬衫 + 普通百褶裙，即使有乐福鞋/长袜，没有领结/领带也只能是学院风。"""
    data = _parse(
        ["JK制服"],
        [
            {"type": "白色衬衫", "color": "白色", "features": ["翻领"]},
            {"type": "黑色百褶短裙", "color": "黑色", "features": ["百褶"]},
            {"type": "黑色乐福鞋", "color": "黑色", "features": []},
            {"type": "白色长袜", "color": "白色", "features": []},
        ],
    )

    assert "JK制服" not in data["style"]
    assert "学院风" in data["style"]


def test_sailor_collar_keeps_jk():
    """带水手领/襟线的制服保留 JK制服。"""
    data = _parse(
        ["JK制服"],
        [
            {"type": "藏青水手领制服上衣", "color": "藏青", "features": ["双蓝襟线"]},
            {"type": "藏青格纹百褶短裙", "color": "藏青", "features": ["格纹"]},
        ],
    )

    assert "JK制服" in data["style"]


def test_school_badge_uniform_keeps_jk():
    """带校徽/校章的成套制服西装保留 JK制服。"""
    data = _parse(
        ["JK制服"],
        [
            {"type": "藏青制服西装外套", "color": "藏青", "features": ["校徽", "双排扣"]},
            {"type": "藏青格纹百褶短裙", "color": "藏青", "features": ["同款格纹"]},
        ],
    )

    assert "JK制服" in data["style"]


def test_uniform_word_alone_is_not_enough():
    """只有「JK制服」单品名/普通衬衫，没有水手领或校徽，不能自证是 JK。"""
    data = _parse(
        ["JK制服"],
        [
            {"type": "白色JK制服衬衫", "color": "白色", "features": ["翻领"]},
            {"type": "黑色百褶短裙", "color": "黑色", "features": ["百褶"]},
        ],
    )

    assert "JK制服" not in data["style"]
    assert "学院风" in data["style"]


def test_jk_without_items_is_removed():
    """没有可验证单品证据（例如只输出风格）时不保留 JK制服。"""
    data = _parse(["JK制服"], [])

    assert "JK制服" not in data["style"]


def test_merged_style_string_keeps_other_styles():
    """兼容模型把多个风格写在同一个字符串里的旧格式。"""
    data = _parse(
        ["JK制服/学院风"],
        [
            {"type": "白色衬衫", "color": "白色", "features": []},
            {"type": "黑色短裙", "color": "黑色", "features": []},
        ],
    )

    assert data["style"] == ["学院风"]


def test_default_prompt_distinguishes_jk_and_preppy():
    """兜底默认 Prompt：领结/领带是 JK 分界；没有领带的衬衫+百褶裙归学院风。"""
    prompt = settings.ai_analysis_prompt
    assert "JK制服 vs 学院风（分界：领结/领带）" in prompt
    assert "明确佩戴领结/领带" in prompt
    assert "没有领结/领带" in prompt
    assert "普通衬衫不要命名为「制服衬衫」" in prompt
    assert "领结/领带是关键强信号" not in prompt
