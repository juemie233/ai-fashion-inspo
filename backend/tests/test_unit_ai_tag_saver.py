"""ai_tag_saver 纯函数单测：标签提取迭代、跨大类近似去重。"""

from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag
from app.services.ai_tag_saver import (
    base_item_type_for_compare,
    iter_extracted_tags,
    save_tags,
)


def _names_by_category(data: dict) -> dict[str, list[str]]:
    """把 iter_extracted_tags 的输出按类别聚合成 {category: [names]}。"""
    result: dict[str, list[str]] = {}
    for name, category, _conf in iter_extracted_tags(data):
        result.setdefault(category, []).append(name)
    return result


def test_atmosphere_dropped_when_similar_to_style():
    """氛围标签与风格标签近似时，只保留风格标签。"""
    data = {
        "style": ["甜美", "法式"],
        "Atmosphere": ["甜美风", "法式感", "浪漫"],
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("style") == ["甜美", "法式"]
    # 甜美风 ≈ 甜美、法式感 ≈ 法式，均被去重；浪漫与风格无关则保留
    assert by_cat.get("atmosphere") == ["浪漫"]


def test_atmosphere_kept_when_no_style_overlap():
    """风格与氛围无近似时，氛围标签正常保留。"""
    data = {
        "style": ["通勤"],
        "Atmosphere": ["浪漫", "优雅"],
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("style") == ["通勤"]
    assert by_cat.get("atmosphere") == ["浪漫", "优雅"]


def test_exact_duplicate_across_style_and_atmosphere():
    """完全相同的标签同时出现在风格和氛围时，氛围侧被丢弃。"""
    data = {
        "style": ["学院风"],
        "Atmosphere": ["学院风"],
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("style") == ["学院风"]
    assert by_cat.get("atmosphere") is None


def test_no_atmosphere_key_is_safe():
    """响应缺少 Atmosphere 字段时不报错，风格标签正常提取。"""
    data = {"style": ["甜美"]}
    by_cat = _names_by_category(data)
    assert by_cat.get("style") == ["甜美"]
    assert by_cat.get("atmosphere") is None


def test_bare_hosiery_type_dropped():
    """袜类 type 无颜色时丢弃；带颜色/长度或公认简称的保留颜色完整名。"""
    data = {
        "items": [
            {"type": "丝袜", "color": ""},
            {"type": "过膝袜", "color": ""},
            {"type": "黑色丝袜", "color": ""},
            {"type": "黑色过膝袜", "color": ""},
            {"type": "白丝", "color": ""},
        ]
    }
    by_cat = _names_by_category(data)
    # 裸词与缺长度丝袜泛称（黑色丝袜）被丢弃；带长度/公认简称的保留，
    # 袜类 item_type 恢复「颜色+单品」完整名（同时产出独立 color 标签）
    assert by_cat.get("item_type") == ["黑色过膝袜", "白丝"]
    assert by_cat.get("color") == ["黑色"]


def test_lengthless_silk_stocking_dropped():
    """「颜色+丝袜」但未写明长度（连裤/过膝/长筒等）的泛称不落为标签。"""
    data = {
        "items": [
            {"type": "黑色丝袜", "color": "黑色"},
            {"type": "黑色半透明肤色丝袜", "color": "黑色"},
            {"type": "肉色半透明肤色丝袜", "color": "肉色"},
            {"type": "哑光肤色丝袜", "color": "肤色"},
            {"type": "黑色连裤丝袜", "color": "黑色"},
            {"type": "黑色透肉连裤袜", "color": "黑色"},
            {"type": "黑丝连裤袜", "color": "黑色"},
        ]
    }
    by_cat = _names_by_category(data)
    # 无长度丝袜泛称全部丢弃；连裤袜等写明长度的保留颜色完整名
    assert by_cat.get("item_type") == [
        "黑色连裤丝袜",
        "黑色透肉连裤袜",
        "黑丝连裤袜",
    ]
    # 被丢弃 type 的 color 字段照常产出
    assert "黑色" in by_cat.get("color", [])
    assert "肉色" in by_cat.get("color", [])


def test_hosiery_color_combined_from_color_field():
    """袜类 type 未带颜色时用 items.color 合成完整名；缺长度泛称仍丢弃。"""
    data = {
        "items": [
            {"type": "连裤袜", "color": "白色"},
            {"type": "过膝袜", "color": "白色"},
            {"type": "丝袜", "color": "黑色"},
        ]
    }
    by_cat = _names_by_category(data)
    # 连裤袜/过膝袜补色后合规；「丝袜」补色后仍是缺长度泛称，丢弃 type
    assert by_cat.get("item_type") == ["白色连裤袜", "白色过膝袜"]
    assert by_cat.get("color") == ["白色", "黑色"]


def test_non_hosiery_item_types_unaffected():
    """非袜类单品不受裸词过滤影响。"""
    data = {
        "items": [
            {"type": "针织衫", "color": ""},
            {"type": "西装外套", "color": ""},
            {"type": "JK制服", "color": ""},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["针织衫", "西装外套", "JK制服"]


def test_bare_hosiery_dropped_from_material_key():
    """袜类裸词从 material 键漏出时同样被丢弃（如 "material": ["丝袜","皮革"]）。"""
    data = {
        "items": [{"type": "黑色过膝袜", "color": "黑色", "features": []}],
        "material": ["丝袜", "皮革"],
    }
    by_cat = _names_by_category(data)
    # 丝袜裸词不产出 material 标签；皮革等正常保留
    assert by_cat.get("material") == ["皮革"]
    assert by_cat.get("item_type") == ["黑色过膝袜"]
    assert by_cat.get("color") == ["黑色"]


def test_bare_hosiery_dropped_from_features():
    """袜类裸词从 items.features（→item_feature）漏出时同样被丢弃。"""
    data = {
        "items": [
            {"type": "白色长筒袜", "color": "白色",
             "features": ["长筒", "纯色", "丝袜"]},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["白色长筒袜"]
    assert by_cat.get("color") == ["白色"]
    # 「丝袜」裸词不产出 item_feature；其它 feature 词保留
    assert by_cat.get("item_feature") == ["长筒", "纯色"]


def test_bare_skirt_length_word_dropped():
    """裙类纯长度裸词（短裙/迷你短裙/超短裙）不落为 item_type。"""
    data = {
        "items": [
            {"type": "短裙", "color": ""},
            {"type": "迷你短裙", "color": ""},
            {"type": "超短裙", "color": ""},
            {"type": "黑色百褶短裙", "color": "黑色"},
            {"type": "格纹百褶短裙", "color": ""},
            {"type": "高腰包臀短裙", "color": ""},
        ]
    }
    by_cat = _names_by_category(data)
    # 裸裙词丢弃；带颜色/款式/图案修饰的正常保留，item_type 保留颜色完整名
    # （同时仍产出独立 color 标签）
    assert by_cat.get("item_type") == ["黑色百褶短裙", "格纹百褶短裙", "高腰包臀短裙"]
    assert by_cat.get("color") == ["黑色"]


def test_skirt_like_words_not_bare_kept():
    """非纯长度裙词（连衣裙/半身裙/长裙等）不受裸裙词过滤影响。"""
    data = {
        "items": [
            {"type": "连衣裙", "color": ""},
            {"type": "半身裙", "color": ""},
            {"type": "长裙", "color": ""},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["连衣裙", "半身裙", "长裙"]


def test_bare_shoe_word_dropped_from_features():
    """鞋靴裸词从 items.features（→item_feature）漏出时被丢弃（如 "features":["细跟","高跟鞋"]）。"""
    data = {
        "items": [
            {"type": "黑色尖头细跟高跟鞋", "color": "黑色",
             "features": ["细跟", "高跟鞋"]},
        ]
    }
    by_cat = _names_by_category(data)
    # 合规 type 保留颜色完整名；裸「高跟鞋」不产出 item_feature 标签，细跟等细节保留
    assert by_cat.get("item_type") == ["黑色尖头细跟高跟鞋"]
    assert by_cat.get("color") == ["黑色"]
    assert by_cat.get("item_feature") == ["细跟"]


def test_bare_shoe_word_dropped_from_type():
    """裸鞋词无颜色时丢弃；有颜色（type 或 color 字段）时保留颜色完整名。"""
    data = {
        "items": [
            {"type": "凉鞋", "color": ""},
            {"type": "乐福鞋", "color": "黑色"},
            {"type": "黑色乐福鞋", "color": "黑色"},
            {"type": "尖头细跟高跟凉鞋", "color": ""},
            {"type": "细跟高跟鞋", "color": "红色"},
        ]
    }
    by_cat = _names_by_category(data)
    # 无颜色的裸鞋丢弃；乐福鞋从 color 字段补全为「黑色乐福鞋」，
    # 细跟高跟鞋补全为「红色细跟高跟鞋」，无颜色但有款式修饰的保留
    assert by_cat.get("item_type") == [
        "黑色乐福鞋",
        "尖头细跟高跟凉鞋",
        "红色细跟高跟鞋",
    ]
    # 同一颜色被两个单品重复输出时只保留一次（snapshot 唯一约束需要）
    assert by_cat.get("color") == ["黑色", "红色"]


def test_bare_shoe_word_dropped_from_design_detail_and_material():
    """鞋靴裸词从 design_detail / material 键漏出时同样被丢弃。"""
    data = {
        "items": [{"type": "黑色高跟鞋", "color": "黑色", "features": []}],
        "design_detail": ["高跟鞋", "尖头"],
        "material": ["皮革", "高跟鞋"],
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("design_detail") == ["尖头"]
    assert by_cat.get("material") == ["皮革"]
    assert by_cat.get("item_type") == ["黑色高跟鞋"]
    assert by_cat.get("color") == ["黑色"]


def test_null_type_and_features_do_not_crash_or_emit_none():
    """type/color/features 为 null 时不能崩溃，也不能写出名为 "None" 的标签。"""
    data = {
        "items": [
            {"type": None, "color": None, "features": None},
            {"type": "黑色过膝袜", "color": "黑色", "features": "纯色、长筒"},
        ]
    }
    by_cat = _names_by_category(data)
    assert "None" not in by_cat.get("item_type", [])
    assert by_cat.get("item_type") == ["黑色过膝袜"]
    assert by_cat.get("color") == ["黑色"]
    assert by_cat.get("item_feature") == ["纯色", "长筒"]


def test_items_string_list_treated_as_item_type():
    data = {"items": ["针织开衫", "半身裙", "白色连裤袜", "红色细跟高跟鞋"]}
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == [
        "针织开衫",
        "半身裙",
        "白色连裤袜",
        "红色细跟高跟鞋",
    ]
    assert by_cat.get("color") == ["白色", "红色"]


def test_duplicate_tags_are_deduped_across_items():
    data = {
        "items": [
            {"type": "黑色乐福鞋", "color": "黑色"},
            {"type": "黑色乐福鞋", "color": "黑色"},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["黑色乐福鞋"]
    assert by_cat.get("color") == ["黑色"]


def test_non_dict_input_is_safe():
    assert list(iter_extracted_tags(None)) == []
    assert list(iter_extracted_tags("bad")) == []


async def test_save_tags_empty_does_not_clear_previous_ai_tags(client):
    """解析失败/空结果不能清掉上一次 AI 标签。"""
    async with async_session() as db:
        db.add(
            Inspiration(
                id="saver-empty",
                source_type="douyin",
                file_path="images/2026-11/saver-empty.jpg",
                media_type="image",
            )
        )
        await db.commit()
        await save_tags(db, "saver-empty", {"style": ["法式"]})
        await db.commit()

    async with async_session() as db:
        assert await save_tags(db, "saver-empty", None) == 0
        await db.commit()

    async with async_session() as db:
        rows = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "saver-empty"
                )
            )
        ).scalars().all()
    assert len(rows) == 1


async def test_save_tags_valid_empty_payload_clears_previous_ai_tags(client):
    """合法全空 payload（模型判定无穿搭内容）属于成功结果，应清掉旧 AI 标签。"""
    async with async_session() as db:
        db.add(
            Inspiration(
                id="saver-valid-empty",
                source_type="douyin",
                file_path="images/2026-11/saver-valid-empty.jpg",
                media_type="image",
            )
        )
        await db.commit()
        await save_tags(db, "saver-valid-empty", {"style": ["法式"]})
        await db.commit()

    async with async_session() as db:
        assert (
            await save_tags(
                db,
                "saver-valid-empty",
                {"style": [], "items": [], "fit": [], "dominant_colors": []},
            )
            == 0
        )
        await db.commit()

    async with async_session() as db:
        rows = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "saver-valid-empty"
                )
            )
        ).scalars().all()
    assert rows == []


def test_bare_hosiery_kept_when_has_color():
    """带颜色的袜类词（黑丝/黑色吊带袜）不被裸袜过滤误杀。"""
    data = {
        "items": [
            {"type": "黑色吊带袜", "color": "黑色", "features": ["蕾丝花边"]},
            {"type": "黑丝", "color": "", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["黑色吊带袜", "黑丝"]
    assert by_cat.get("color") == ["黑色"]


def test_color_not_duplicated_when_type_already_has_color_word():
    """「小白鞋」「黑丝」自带颜色语义，不再叠加 color 字段里的颜色词。"""
    data = {
        "items": [
            {"type": "小白鞋", "color": "白色", "features": []},
            {"type": "黑丝", "color": "黑色", "features": []},
            {"type": "白色连裤袜", "color": "白色", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["小白鞋", "黑丝", "白色连裤袜"]
    assert by_cat.get("color") == ["白色", "黑色"]


def test_hosiery_and_shoe_plain_words_keep_color():
    """「袜子」「鞋子」这类以「子」结尾的泛称也按袜/鞋保留颜色；裸词仍丢弃。"""
    data = {
        "items": [
            {"type": "袜子", "color": "白色", "features": []},
            {"type": "鞋子", "color": "黑色", "features": []},
            {"type": "袜子", "color": "", "features": []},
            {"type": "鞋子", "color": "", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["白色袜子", "黑色鞋子"]
    assert by_cat.get("color") == ["白色", "黑色"]


def test_red_sole_heel_still_prepends_color_field():
    """「红底」是鞋底细节不是整体颜色，color 字段的黑色仍要补到单品名前。"""
    data = {
        "items": [
            {"type": "尖头细跟红底高跟鞋", "color": "黑色", "features": ["红底"]},
            {"type": "红底高跟鞋", "color": "黑色", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == [
        "黑色尖头细跟红底高跟鞋",
        "黑色红底高跟鞋",
    ]
    assert by_cat.get("color") == ["黑色"]


def test_placeholder_color_ignored_for_hosiery_and_shoes():
    """color 为「无/未知」等占位值时按空颜色处理：已有前缀颜色照常保留，裸鞋仍丢弃。"""
    data = {
        "items": [
            {"type": "白色连裤袜", "color": "无", "features": []},
            {"type": "高跟鞋", "color": "未知", "features": []},
            {"type": "鞋子", "color": "none", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == ["白色连裤袜"]
    assert by_cat.get("color") == ["白色"]


def test_multiple_leading_color_prefixes_are_split():
    """叠加颜色前缀（粉色 + 豹纹）逐个识别：保留完整 item_type，颜色仍拆成独立 color。"""
    data = {
        "items": [{"type": "粉色豹纹连衣裙", "color": "粉色", "features": []}]
    }
    tags = list(
        iter_extracted_tags(data, color_prefixes=("粉色", "豹纹"))
    )
    by_cat: dict[str, list[str]] = {}
    for name, category, _conf in tags:
        by_cat.setdefault(category, []).append(name)
    assert by_cat.get("item_type") == ["粉色豹纹连衣裙"]
    assert set(by_cat.get("color") or []) == {"粉色", "豹纹"}


def test_all_item_types_keep_color_prefix_not_bare_names():
    """回归：模型输出彩色完整单品名时，不能落成「衬衫/风衣/条纹领带/格纹短裙」。"""
    data = {
        "items": [
            {"type": "酒红条纹领带", "color": "酒红", "features": ["条纹"]},
            {"type": "深灰格纹短裙", "color": "深灰", "features": ["格纹"]},
            {"type": "白色衬衫", "color": "白色", "features": ["V领"]},
            {"type": "米白风衣", "color": "米白", "features": ["双排扣"]},
            {"type": "衬衫", "color": "蓝色", "features": []},
        ]
    }
    by_cat = _names_by_category(data)
    assert by_cat.get("item_type") == [
        "酒红条纹领带",
        "深灰格纹短裙",
        "白色衬衫",
        "米白风衣",
        "蓝色衬衫",
    ]
    for bare in ("条纹领带", "格纹短裙", "衬衫", "风衣"):
        assert bare not in (by_cat.get("item_type") or [])
    assert {"酒红", "深灰", "白色", "米色", "蓝色"} <= set(by_cat.get("color") or [])


def test_base_item_type_for_compare_strips_colors_for_all_item_types():
    """视频换装对比：所有品类 item_type 都先剥离颜色前缀再比较基础单品名。"""
    assert base_item_type_for_compare("白色衬衫") == "衬衫"
    assert base_item_type_for_compare("酒红条纹领带", ["酒红"]) == "条纹领带"
    assert base_item_type_for_compare("深灰格纹短裙", ["深灰"]) == "格纹短裙"
