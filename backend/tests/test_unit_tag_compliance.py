"""tag_compliance 公共规则单测：四类裸词判定与不合规原因分类。

该模块是「打标落库过滤」与「存量标签治理扫描」共用的口径来源，规则一旦被
误改会同时影响两处，故单独锁边界（回归集 test_tag_rule_regression.py 用真实
模型响应覆盖端到端行为，本文件覆盖规则本身的边界）。
"""

import pytest

from app.utils.tag_compliance import (
    NONCOMPLIANT_REASONS,
    classify_noncompliant,
    compose_colored_item_type,
    is_bare_garment_word,
    is_bare_hosiery_word,
    is_bare_shoe_word,
    is_bare_skirt_word,
    is_color_carry_item_type,
    is_hosiery_item_name,
    is_lengthless_silk_word,
    is_shoe_item_name,
    item_type_has_color_word,
)


@pytest.mark.parametrize("name", ["丝袜", "过膝袜", "吊带袜", "连裤袜", "袜套", "堆堆袜", "袜子"])
def test_bare_hosiery_hit(name: str) -> None:
    """无颜色袜类词判为裸词。"""
    assert is_bare_hosiery_word(name)


@pytest.mark.parametrize(
    "name", ["黑色丝袜", "黑色过膝袜", "黑色连裤袜", "白丝", "黑丝", "白色堆堆袜"]
)
def test_bare_hosiery_miss(name: str) -> None:
    """带颜色或非袜类后缀（白丝/黑丝）不判为袜类裸词。"""
    assert not is_bare_hosiery_word(name)


@pytest.mark.parametrize(
    "name", ["黑色丝袜", "肉色半透明肤色丝袜", "哑光肤色丝袜", "白色肉色丝袜"]
)
def test_lengthless_silk_hit(name: str) -> None:
    """以「丝袜」结尾但无长度维度 → 缺长度泛称。"""
    assert is_lengthless_silk_word(name)


@pytest.mark.parametrize(
    "name", ["黑色连裤丝袜", "黑色透肉连裤袜", "肉色过膝丝袜", "黑丝", "白丝"]
)
def test_lengthless_silk_miss(name: str) -> None:
    """写明长度维度（或非「丝袜」结尾）不判为缺长度泛称。"""
    assert not is_lengthless_silk_word(name)


@pytest.mark.parametrize("name", ["短裙", "迷你短裙", "超短裙", "迷你裙"])
def test_bare_skirt_hit(name: str) -> None:
    """仅由长度词 + 裙构成 → 裸裙词。"""
    assert is_bare_skirt_word(name)


@pytest.mark.parametrize(
    "name",
    [
        "长裙", "半身裙", "连衣裙", "格纹百褶短裙", "黑色百褶短裙",
        "高腰包臀短裙", "A字短裙", "藏青格纹百褶短裙",
    ],
)
def test_bare_skirt_miss(name: str) -> None:
    """含颜色/款式/图案修饰或非长度裸词的裙装名保留。"""
    assert not is_bare_skirt_word(name)


@pytest.mark.parametrize(
    "name",
    [
        "鞋子", "高跟鞋", "凉鞋", "高跟凉鞋", "乐福鞋", "牛津鞋", "德比鞋",
        "马丁靴", "高筒靴", "骑士靴", "凉拖",
    ],
)
def test_bare_shoe_hit(name: str) -> None:
    """整名恰为固有鞋靴品类名 → 裸鞋词（含无颜色的跟型组合词如「高跟凉鞋」）。"""
    assert is_bare_shoe_word(name)


@pytest.mark.parametrize(
    "name",
    [
        "黑色高跟鞋", "尖头细跟高跟鞋", "黑色乐福鞋", "黑色牛津鞋",
        "小白鞋", "黑色尖头细跟高跟靴", "黑色高跟凉鞋",
        "豹纹尖头细跟高跟凉鞋", "尖头细跟高跟凉鞋",
    ],
)
def test_bare_shoe_miss(name: str) -> None:
    """带颜色/款式修饰的整名不判为裸鞋词。"""
    assert not is_bare_shoe_word(name)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("丝袜", "bare_hosiery"),
        ("黑色丝袜", "lengthless_silk"),
        ("短裙", "bare_skirt"),
        ("高跟鞋", "bare_shoe"),
    ],
)
def test_classify_noncompliant(name: str, reason: str) -> None:
    """原因码分类稳定（同一名称恒为同一原因），且都在说明表中登记。"""
    assert classify_noncompliant(name) == reason
    assert reason in NONCOMPLIANT_REASONS


@pytest.mark.parametrize(
    "name",
    ["黑色过膝袜", "黑色连裤丝袜", "黑色百褶短裙", "尖头细跟高跟鞋", "针织衫"],
)
def test_classify_noncompliant_none(name: str) -> None:
    """合规标签返回 None。"""
    assert classify_noncompliant(name) is None
    assert not is_bare_garment_word(name)


@pytest.mark.parametrize(
    "name", ["丝袜", "黑色丝袜", "短裙", "高跟鞋"]
)
def test_is_bare_garment_word_union(name: str) -> None:
    """组合判定：四类任一命中即为需丢弃的裸词。"""
    assert is_bare_garment_word(name)


@pytest.mark.parametrize(
    "name",
    ["连裤袜", "白色过膝袜", "袜子", "白色袜子", "黑丝", "白丝", "肉丝", "光腿神器", "堆堆袜"],
)
def test_is_hosiery_item_name(name: str) -> None:
    """袜类/丝袜单品名（含袜子、简称、光腿神器）识别为保留颜色品类。"""
    assert is_hosiery_item_name(name)


@pytest.mark.parametrize(
    "name", ["高跟鞋", "红色细跟高跟鞋", "切尔西短靴", "凉拖", "靴子", "鞋子", "白色鞋子"]
)
def test_is_shoe_item_name(name: str) -> None:
    """以鞋/靴/靴子/鞋子/拖结尾的鞋靴单品识别为保留颜色品类。"""
    assert is_shoe_item_name(name)


@pytest.mark.parametrize(
    ("name", "color", "expected"),
    [
        ("小白鞋", "白色", True),
        ("白鞋", "白色", True),
        ("黑丝", "黑色", True),
        ("黑丝连裤袜", "黑色", True),
        ("白色连裤袜", "白色", True),
        ("彩色厚底凉鞋", "彩色", True),
        ("透明丝袜", "透明", True),
        # 「红底」是鞋底细节不是整体颜色：仍需前置 color 字段的黑色
        ("尖头细跟红底高跟鞋", "黑色", False),
        ("红底高跟鞋", "黑色", False),
        ("连裤袜", "米白色", False),
    ],
)
def test_item_type_has_color_word_specific_color(
    name: str, color: str, expected: bool
) -> None:
    """传入具体颜色时只认名称自身已带该颜色，避免「红底」误判为整体颜色。"""
    assert item_type_has_color_word(name, color) is expected


def test_compose_colored_item_type_keeps_red_sole_color():
    """红底高跟鞋 + color 黑色 必须补上黑色，而不是被「红底」误判为已带色。"""
    assert compose_colored_item_type("尖头细跟红底高跟鞋", "黑色") == "黑色尖头细跟红底高跟鞋"
    assert compose_colored_item_type("红底高跟鞋", "黑色") == "黑色红底高跟鞋"
    assert compose_colored_item_type("小白鞋", "白色") == "小白鞋"
    assert compose_colored_item_type("白色连裤袜", "白色") == "白色连裤袜"


@pytest.mark.parametrize(
    "name", ["白色连裤袜", "红色细跟高跟鞋", "黑色乐福鞋", "小白鞋", "黑丝"]
)
def test_is_color_carry_item_type(name: str) -> None:
    """袜类/鞋靴属于最终 item_type 保留「颜色+单品」完整名的品类。"""
    assert is_color_carry_item_type(name)


@pytest.mark.parametrize(
    "name", ["黑色百褶短裙", "白色针织开衫", "连衣裙", "丝巾", "皮革"]
)
def test_is_color_carry_item_type_miss(name: str) -> None:
    """裙装/上衣/配饰等其它品类不保留颜色前缀，仍拆成独立 color 关联。"""
    assert not is_color_carry_item_type(name)
