"""f2 导入链路的纯函数辅助（``f2.common`` / ``f2.plan``）属性测试（Hypothesis）。

覆盖作者名归一、文件 caption/话题、作品短哈希、新/旧平台 ID 双口径、
原帖链接、分段 asset_key 与垃圾桶集合拆分，并固化改名合并回归样例。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from hypothesis import example, given, strategies as st

from app.services.f2.common import ParsedFile, normalize_author
from app.services.f2.plan import (
    _split_by_trash,
    asset_key,
    legacy_platform_id_for,
    platform_id_for,
    platform_ids_for,
    source_url_for,
    work_hash,
)
from property_strategies import safe_tag_word

_TRAILING_RE = re.compile(r"[√\s_\.0-9~～〜]+$")


def _item(
    *,
    work_key: str = "作品键",
    kind: str = "image",
    index: int = 1,
    aweme_id: str = "",
    body: str = "",
) -> ParsedFile:
    return ParsedFile(
        path=Path("media") / ("x.jpg" if kind != "video" else "x.mp4"),
        author_dir="作者目录",
        author_key="作者",
        work_key=work_key,
        created="2026-12-20 10-00-00",
        body=body,
        kind=kind,
        index=index,
        media_type="image" if kind == "image" else "video",
        size=0,
        aweme_id=aweme_id,
    )


@given(st.one_of(st.none(), st.text(max_size=20)))
@example("里香1√")
@example("里香2√")
@example("美羊羊桑～")
@example("美羊羊桑~")
@example("美羊羊桑〜")
@example("  Nana.  ")
@example("")
def test_normalize_author_contract_and_idempotent(name: str | None):
    out = normalize_author(name)  # type: ignore[arg-type]
    expected = _TRAILING_RE.sub("", (name or "").strip())
    assert out == expected
    assert normalize_author(out) == out
    assert not _TRAILING_RE.search(out)


@given(st.text(alphabet="甜美风法式日系", min_size=1, max_size=4), st.integers(0, 3), st.integers(0, 3))
@example("里香", 1, 2)
def test_normalize_author_merges_split_author_dirs(base: str, first: int, second: int):
    assert normalize_author(f"{base}{first}√") == normalize_author(f"{base}{second}√")


@given(st.text(max_size=30))
@example("作品键")
def test_work_hash_is_stable_twelve_hex(work_key: str):
    key = work_hash(work_key)
    assert key == hashlib.sha1(work_key.encode("utf-8")).hexdigest()[:12]
    assert len(key) == 12
    assert all(char in "0123456789abcdef" for char in key)
    assert work_hash(work_key) == key


@given(st.text(max_size=30))
@example("白色_衬衫  #法式  #法式 #日系")
def test_parsed_file_caption_normalizes_underscores_and_whitespace(body: str):
    caption = _item(body=body).caption
    assert caption == re.sub(r"\s+", " ", body.replace("_", " ")).strip()
    assert "_" not in caption
    assert "  " not in caption
    assert caption == caption.strip()


@given(st.lists(safe_tag_word, max_size=5))
@example(["法式", "日系", "法式"])
def test_parsed_file_hashtags_dedupe_and_preserve_order(tags: list[str]):
    body = " ".join(f"#{tag}" for tag in tags)
    expected: list[str] = []
    for tag in tags:
        if tag not in expected:
            expected.append(tag)
    assert _item(body=body).hashtags == expected


@given(
    st.text(max_size=12),
    st.sampled_from(["image", "video", "live", "cover", "other"]),
    st.integers(min_value=0, max_value=20),
    st.one_of(st.just(""), st.from_regex(r"\d{19}", fullmatch=True)),
)
@example("作品键", "image", 1, "1234567890123456789")
@example("作品键", "video", 0, "")
def test_platform_ids_dual_scheme_contract(work_key: str, kind: str, index: int, aweme_id: str):
    item = _item(work_key=work_key, kind=kind, index=index, aweme_id=aweme_id)
    suffix = f"{kind}{index}" if kind in ("image", "live") else kind
    legacy = f"f2:{work_hash(work_key)}#{suffix}"
    primary = f"f2:{aweme_id}#{suffix}" if aweme_id else legacy
    assert legacy_platform_id_for(item) == legacy
    assert platform_id_for(item) == primary
    ids = platform_ids_for(item)
    assert ids == ([primary, legacy] if primary != legacy else [primary])
    assert len(set(ids)) == len(ids)
    if not aweme_id:
        assert ids == [primary] == [legacy]
    else:
        assert len(ids) == 2
        assert ids[0] != ids[1]


@given(
    st.text(max_size=10),
    st.sampled_from(["image", "video", "live", "cover"]),
    st.one_of(st.just(""), st.from_regex(r"\d{5,19}", fullmatch=True)),
    st.booleans(),
)
@example("作品键", "image", "123456789", True)
@example("作品键", "cover", "123456789", True)
@example("作品键", "image", "", True)
def test_source_url_for_contract(work_key: str, kind: str, aweme_id: str, is_video_work: bool):
    out = source_url_for(
        _item(work_key=work_key, kind=kind, aweme_id=aweme_id),
        is_video_work,
    )
    if not aweme_id:
        assert out is None
    else:
        path = "video" if is_video_work or kind == "video" else "note"
        assert out == f"https://www.douyin.com/{path}/{aweme_id}"


@given(
    st.text(max_size=10),
    st.sampled_from(["image", "video", "live"]),
    st.integers(min_value=0, max_value=10),
    st.one_of(st.just(""), st.from_regex(r"\d{19}", fullmatch=True)),
)
@example("作品键", "image", 1, "")
@example("作品键", "live", 2, "1234567890123456789")
def test_asset_key_contract(work_key: str, kind: str, index: int, aweme_id: str):
    item = _item(work_key=work_key, kind=kind, index=index, aweme_id=aweme_id)
    assert asset_key(item) == f"{work_key}#{kind}{index}"
    other_id = "1234567890123456789" if not aweme_id else ""
    other = _item(work_key=work_key, kind=kind, index=index, aweme_id=other_id)
    assert asset_key(other) == asset_key(item)


@given(st.lists(st.tuples(st.text(max_size=5), st.booleans()), max_size=15))
@example([("作品1", True), ("作品2", False), ("作品1", False)])
def test_split_by_trash_partitions_rows(rows: list[tuple[str, bool]]):
    live, trash = _split_by_trash(rows)
    assert live == {value for value, alive in rows if alive}
    assert trash == {value for value, alive in rows if not alive}
