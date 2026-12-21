"""AI 打标合规规则：服装裸词判定（落库过滤与存量标签治理共用同一份口径）。

规则集中在此模块，避免「打标落库过滤」与「存量标签治理扫描」出现两套口径：

- 打标链路（``app/services/ai_tag_saver.py``）用 :func:`is_bare_garment_word`
  在产出前丢弃裸词，保证新标签符合命名口径；
- 标签治理（``tag_health`` 的 ``noncompliant`` 类）用
  :func:`classify_noncompliant` 给出不合规原因，供人工确认后批量重命名 /
  合并 / 删除关联。

判定口径（与提示词约束一致，见 README「标签类别体系」）：

1. 袜类裸词：以袜类结尾词收尾且整名不含颜色（「丝袜」「过膝袜」「吊带袜」）——
   用于模型原始 type 的落库过滤；
2. 缺长度丝袜：以「丝袜」结尾但整名不含任何长度/形态维度
   （「黑色丝袜」「肉色半透明肤色丝袜」）——无法区分连裤/过膝/长筒；
3. 裙类纯长度裸词：整名仅由长度词 + 「裙」构成（「短裙」「迷你短裙」）；
4. 鞋靴裸品类名：整名恰为固有鞋靴词（「高跟鞋」「凉鞋」「乐福鞋」）。

2026-12-16 起颜色由独立 `color` 关联表达，存量健康度扫描使用
``classify_noncompliant_stored``：裸鞋/裸裙基础名不再因缺少颜色被误报，
只保留「缺长度丝袜/无长度袜类泛称」检查。

2026-12-19 起 AI 打标最终结果对袜类/丝袜与鞋靴恢复「颜色+单品」完整名
（如「白色连裤袜」「红色细跟高跟鞋」）。

2026-12-21 起该口径扩展到**所有品类**：AI 打标的 ``item_type`` 统一保留
「颜色+单品/关键款式」完整名（如「白色衬衫」「卡其色风衣」「酒红条纹领带」
「深灰格纹百褶短裙」），不再把颜色拆出后留下「衬衫」「风衣」「条纹领带」
「格纹短裙」这类泛化标签；独立 ``color`` 关联仍照常产出。:func:`is_color_carry_item_type`
继续用于识别袜类/鞋靴（最终名称裸词校验与历史颜色恢复迁移的边界）。

带颜色 / 款式 / 图案 / 材质修饰的整名不匹配上述任一规则，正常保留
（如「黑色过膝袜」「黑色连裤丝袜」「尖头细跟高跟鞋」「格纹百褶短裙」）。
"""

# 袜类结尾词：命中其一即视为袜类单品名
# 注意「袜子」以「子」结尾，必须单列（否则「白色袜子」会被当成非袜类拆色）
HOSIERY_TYPE_SUFFIXES = (
    "丝袜", "长筒袜", "过膝袜", "连裤袜", "中筒袜", "短袜", "船袜",
    "网袜", "渔网袜", "堆堆袜", "踝袜", "袜套", "袜子", "袜",
)

# 袜类常见简称：不属于 HOSIERY_TYPE_SUFFIXES 结尾，但同样按袜类单品处理
HOSIERY_SHORT_ITEM_NAMES = frozenset({"黑丝", "白丝", "肉丝"})
# 袜类补充后缀：光腿神器（肤色打底裤袜）按袜类归口
_HOSIERY_EXTRA_SUFFIXES = ("光腿神器",)
_HOSIERY_ITEM_SUFFIXES = HOSIERY_TYPE_SUFFIXES + _HOSIERY_EXTRA_SUFFIXES
# 鞋靴单品结尾词（含「靴子」「鞋子」这类以「子」结尾的写法）
SHOE_ITEM_SUFFIXES = ("鞋", "靴", "靴子", "鞋子", "拖")

# 颜色描述词：整名含其一即视为「带了颜色」，不属于裸词（不误丢）
COLOR_HINTS = (
    "黑", "白", "红", "橙", "黄", "绿", "蓝", "紫", "灰", "银",
    "金", "棕", "粉", "米", "肤", "青", "肉",
)

# 裙类「纯长度修饰词」：按长度降序排列，匹配时优先吃掉长词（「超短」先于「短」）
SKIRT_LENGTH_WORDS = ("迷你", "超短", "短")

# 丝袜类「长度/形态维度词」：丝袜单品名至少应写明一种，否则无法区分长度
HOSIERY_LENGTH_HINTS = (
    "连裤", "过膝", "及膝", "膝上", "大腿", "长筒", "中筒", "及踝",
    "踩脚", "船袜", "短袜", "吊带", "堆堆", "渔网", "袜套",
)

# 鞋靴类「裸品类名」：整名恰等于表内词才算裸词（带修饰的整名不匹配）
# 注意：小白鞋本身含颜色语义，不列入。
SHOE_BARE_WORDS = frozenset({
    # 鞋
    "鞋子", "高跟鞋", "中跟鞋", "低跟鞋", "细跟鞋", "粗跟鞋", "坡跟鞋", "猫跟鞋",
    "凉鞋", "高跟凉鞋", "凉拖", "拖鞋", "人字拖", "洞洞鞋", "沙滩鞋",
    "乐福鞋", "牛津鞋", "德比鞋", "帆布鞋", "运动鞋", "跑鞋", "板鞋", "老爹鞋",
    "皮鞋", "单鞋", "玛丽珍鞋", "芭蕾鞋", "豆豆鞋", "穆勒鞋", "渔夫鞋",
    "布鞋", "绣花鞋", "德训鞋", "网面鞋",
    # 靴
    "靴子", "短靴", "长靴", "中筒靴", "高筒靴", "踝靴", "马丁靴", "切尔西靴",
    "骑士靴", "袜靴", "雪地靴", "过膝靴", "及膝靴", "雨靴", "筒靴",
    "机车靴", "沙漠靴",
})

# 不合规原因码 -> 中文说明（供治理面板展示）
NONCOMPLIANT_REASONS: dict[str, str] = {
    "bare_hosiery": "袜类裸词：只有品类没有颜色",
    "lengthless_silk": "丝袜缺长度：未写明连裤/过膝/长筒",
    "bare_skirt": "裙类裸词：只有长度没有颜色款式",
    "bare_shoe": "鞋靴裸词：只有品类没有颜色款式",
}


def is_bare_hosiery_word(name: str) -> bool:
    """判断标签名是否为「无颜色修饰的袜类裸品类名」。

    判定规则：名称以袜类结尾词收尾，且整名不含任何颜色描述字
    （如「丝袜」「过膝袜」「吊带袜」→ True；「黑色丝袜」「白丝」→ False）。
    """
    if not name.endswith(HOSIERY_TYPE_SUFFIXES):
        return False
    return not any(hint in name for hint in COLOR_HINTS)


def is_lengthless_silk_word(name: str) -> bool:
    """判断标签名是否为「缺长度维度的丝袜泛称」。

    丝袜单品名若以「丝袜」结尾、却整名不含任何长度/形态维度词，则无法
    区分连裤袜/过膝袜/长筒袜，判为不合格泛称（如「黑色丝袜」「肉色半透明
    肤色丝袜」「哑光肤色丝袜」→ True；「黑色连裤丝袜」「黑色透肉连裤袜」
    → False，正常保留）。「黑丝/白丝」是公认的黑色连裤丝袜简称（库内既有
    标签），不在此列。
    """
    if not name.endswith("丝袜"):
        return False
    return not any(hint in name for hint in HOSIERY_LENGTH_HINTS)


def is_bare_skirt_word(name: str) -> bool:
    """判断标签名是否为「仅长度修饰的裙类裸词」。

    判定规则：以「裙」收尾，且去掉尾字后剩余部分只能由纯长度词
    （短/迷你/超短）拼成，不含任何颜色/款式/图案/材质修饰
    （如「短裙」「迷你短裙」「超短裙」→ True；「黑色百褶短裙」
    「格纹百褶短裙」「高腰包臀短裙」→ False，正常保留）。
    """
    if not name.endswith("裙"):
        return False
    rest = name[:-1]
    while rest:
        for word in SKIRT_LENGTH_WORDS:
            if rest.startswith(word):
                rest = rest[len(word):]
                break
        else:
            # 存在长度词以外的修饰（颜色/款式/图案/材质）→ 不属于裸裙词
            return False
    return True


def is_bare_shoe_word(name: str) -> bool:
    """判断标签名是否为鞋靴固有裸品类名（如「高跟鞋」「凉鞋」「短靴」）。"""
    return name in SHOE_BARE_WORDS


def is_hosiery_item_name(name: str) -> bool:
    """判断名称是否为袜类/丝袜单品（用于最终 item_type 保留颜色完整名）。

    覆盖袜类后缀（丝袜/连裤袜/过膝袜/…）、常见简称（黑丝/白丝/肉丝）
    与光腿神器。
    """
    if not name:
        return False
    if name in HOSIERY_SHORT_ITEM_NAMES:
        return True
    return name.endswith(_HOSIERY_ITEM_SUFFIXES)


def is_shoe_item_name(name: str) -> bool:
    """判断名称是否为鞋靴单品（以鞋/靴/靴子/拖结尾）。"""
    return bool(name) and name.endswith(SHOE_ITEM_SUFFIXES)


def is_color_carry_item_type(name: str) -> bool:
    """判断是否为袜类/鞋靴单品（按最终完整名做裸词校验与历史恢复迁移的边界）。

    2026-12-21 起所有品类 item_type 都保留颜色完整名；本函数仍专指袜类/鞋靴，
    供落库裸词校验（按最终名称校验）与历史颜色恢复迁移使用。
    """
    return is_hosiery_item_name(name) or is_shoe_item_name(name)


_SINGLE_COLOR_ITEM_SUFFIX_CHARS = ("鞋", "靴", "拖", "袜")


def item_type_has_color_word(name: str, color: str = "") -> bool:
    """判断单品名自身是否已含颜色语义（避免「白色」+「小白鞋」叠成重复色名）。

    - 传入 ``color`` 时只判断该颜色是否已写在名称开头/自身（如「白色连裤袜」
      「小白鞋」「黑丝」「白鞋」「彩色厚底凉鞋」），不会把「尖头细跟红底高跟鞋」
      里的「红底」误判为整体颜色而漏加 color 字段的颜色；
    - 未传 ``color``（存量基础标签探测）时按常见颜色字宽泛判定。
    """
    if not color:
        return any(hint in name for hint in COLOR_HINTS)
    if name.startswith(color):
        return True
    stem = color[:-1] if color.endswith("色") and len(color) > 1 else color
    if len(stem) >= 2 and name.startswith(stem):
        return True
    if name.startswith(("黑丝", "白丝", "肉丝")):
        return True
    if len(name) >= 2 and name[0] == "小" and name[1] in COLOR_HINTS:
        return True
    return (
        len(name) >= 2
        and name[0] in COLOR_HINTS
        and name[1] in _SINGLE_COLOR_ITEM_SUFFIX_CHARS
    )


def compose_colored_item_type(base_name: str, color: str) -> str:
    """把颜色合成到基础单品名前（袜类/丝袜与鞋靴完整名口径）。

    原名单品名已含颜色语义（如「小白鞋」「黑丝」「透明丝袜」）时不重复叠加；
    无颜色或基础名为空时原样返回。
    """
    if not base_name:
        return ""
    if not color or item_type_has_color_word(base_name, color):
        return base_name
    return f"{color}{base_name}"


def is_bare_garment_word(name: str) -> bool:
    """判断标签名是否为需要丢弃的服装裸词。

    覆盖四类：袜类裸词 / 缺长度丝袜泛称 / 裙类纯长度裸词 / 鞋靴固有裸品类名。
    打标链路在产出标签前调用本函数，命中即丢弃。
    """
    return (
        is_bare_hosiery_word(name)
        or is_lengthless_silk_word(name)
        or is_bare_skirt_word(name)
        or is_bare_shoe_word(name)
    )


def classify_noncompliant(name: str) -> str | None:
    """返回标签名的不合规原因码；合规返回 None。

    原因码见 :data:`NONCOMPLIANT_REASONS`。判定顺序与
    :func:`is_bare_garment_word` 一致（先袜类裸词，再缺长度丝袜，最后裙/鞋），
    保证同一名称的原因归类稳定可复现。
    """
    if is_bare_hosiery_word(name):
        return "bare_hosiery"
    if is_lengthless_silk_word(name):
        return "lengthless_silk"
    if is_bare_skirt_word(name):
        return "bare_skirt"
    if is_bare_shoe_word(name):
        return "bare_shoe"
    return None


def classify_noncompliant_stored(name: str) -> str | None:
    """存量标签扫描口径（颜色已拆成独立 color 关联后，兼容新袜/鞋带色口径）。

    item_type 名称不再强制承担颜色信息（2026-12-19 起袜类/鞋靴又恢复
    「颜色+单品」完整名，两种形态都可能存在于存量库）：
    - 袜类/鞋靴/裙类的「无颜色」不直接判不合规（乐福鞋、过膝袜、短裙等
      基础单品名与 `白色连裤袜`/`红色细跟高跟鞋` 都合法）；
    - 仍要求丝袜写明长度（避免「丝袜」「黑色丝袜」无法区分连裤/过膝/长筒）；
    - `袜子` 这类无长度泛称继续判 bare_hosiery。
    """
    if is_bare_hosiery_word(name) and not any(
        hint in name for hint in HOSIERY_LENGTH_HINTS
    ):
        return "bare_hosiery"
    if is_lengthless_silk_word(name):
        return "lengthless_silk"
    return None
