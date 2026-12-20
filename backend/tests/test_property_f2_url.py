"""f2 主页链接 / sec_user_id 解析的属性测试（Hypothesis）。"""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from app.services.f2.fetch import (
    _SEC_USER_ID_RE,
    like_user_url,
    profile_author,
    profile_display,
)
from property_strategies import sec_user_id


@given(st.text(max_size=40))
def test_like_user_url_is_idempotent_and_matches_contract(raw: str):
    value = raw.strip()
    first = like_user_url(raw)
    assert like_user_url(first) == first
    if not value:
        assert first == ""
    elif value.startswith(("http://", "https://")):
        assert first == value
    else:
        assert first == f"https://www.douyin.com/user/{value}"


@given(sec_user_id)
def test_profile_author_accepts_bare_sec_user_id(sec: str):
    assert _SEC_USER_ID_RE.match(sec)
    assert profile_author(sec) == {
        "sec_user_id": sec,
        "nickname": "",
        "aweme_count": 0,
    }


@given(
    sec_user_id,
    st.sampled_from(["", "/", "?from=share&x=1", "/?a=1", "//"]),
    st.sampled_from(["", "  ", "\t"]),
)
@example("MS4wLjABAAAA12345678", "?from=share", "  ")
@example("MS4wLjABAAAA12345678", "/", "")
def test_profile_author_accepts_profile_url_variants(sec: str, suffix: str, padding: str):
    raw = f"{padding}https://www.douyin.com/user/{sec}{suffix}{padding}"
    parsed = profile_author(raw)
    assert parsed == {"sec_user_id": sec, "nickname": "", "aweme_count": 0}


@given(st.text(max_size=80))
def test_profile_author_never_raises_and_returns_valid_shape(raw: str):
    result = profile_author(raw)
    if result is not None:
        assert set(result) == {"sec_user_id", "nickname", "aweme_count"}
        assert _SEC_USER_ID_RE.match(result["sec_user_id"])
        assert result["nickname"] == ""
        assert result["aweme_count"] == 0


@given(
    st.text(alphabet="0123456789", min_size=1, max_size=14),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=10),
)
def test_profile_author_rejects_numeric_ids_and_short_links(digits: str, token: str):
    assert profile_author(digits) is None
    assert profile_author(f"https://v.douyin.com/{token}/") is None
    # sec id 格式固定前缀后至少 8 位，过短或前缀不符一律拒绝
    assert profile_author("MS4wLjABAAAA" + token[:7]) is None
    assert profile_author(f"https://www.douyin.com/user/{token}") is None


@given(st.text(max_size=30), st.text(max_size=30))
def test_profile_display_uses_nickname_or_sec_fallback(nickname: str, sec: str):
    out = profile_display({"nickname": nickname, "sec_user_id": sec})
    if nickname.strip():
        assert out == nickname.strip()
    else:
        assert out == f"（未命名 {sec[:12]}…）"
