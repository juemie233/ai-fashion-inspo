"""属性测试（Hypothesis）共享策略。

约定：
- 属性测试文件名统一 ``test_property_*.py``，只测**纯函数/确定性逻辑**，不碰
  真实 DB、网络、文件系统或时间，保证默认 100 例仍在秒级完成；
- 领域输入（标签名、sec_user_id、CSV 单元格、dHash）优先复用本模块的策略，
  避免各测试文件各造一张字符表；
- 失败时 Hypothesis 会自动缩小反例并打印复现 seed；样例库在 ``.hypothesis/``
  （已 gitignore），换机器/干净 checkout 不依赖历史样例。
"""

from __future__ import annotations

from hypothesis import strategies as st

# 标签名常见字符：中文、英数、常见后缀/标点/空白/表情，覆盖归一化与校验分支
TAG_CHARS = (
    "甜美风感染氛围系款色黑白红蓝绿米白亚麻针织丝绸牛仔JKabcXYZ0123456789"
    "-_ 　。！？…~（）()#√"
)
tag_text = st.text(alphabet=TAG_CHARS, min_size=1, max_size=24)
safe_chinese_tag = st.text(
    alphabet="甜美风感染氛围系款色黑白红蓝绿米白亚麻针织丝绸牛仔",
    min_size=1,
    max_size=12,
)

# 抖音 sec_user_id：MS4wLjABAAAA + 8..28 位字母数字下划线连字符
SEC_USER_ID_TAIL = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)
sec_user_id = st.builds(
    lambda tail: f"MS4wLjABAAAA{tail}",
    st.text(alphabet=SEC_USER_ID_TAIL, min_size=8, max_size=28),
)

# CSV 单元格文本：覆盖公式前缀、引号、逗号、换行与 Unicode
csv_cell = st.text(max_size=40)
formula_cell = st.one_of(
    st.sampled_from(["=", "+", "-", "@", "\t", "\r"]).flatmap(
        lambda prefix: st.text(max_size=30).map(lambda body: prefix + body)
    ),
    st.text(max_size=30),
)

# 64 位 dHash 十六进制串（16 位）
hex_hash64 = st.integers(min_value=0, max_value=2**64 - 1).map(lambda v: f"{v:016x}")
