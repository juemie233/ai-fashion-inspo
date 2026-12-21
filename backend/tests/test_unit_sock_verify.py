"""sock_verify（高风险袜类二次验证）单元测试。

覆盖：
- 风险识别（过膝/大腿/长筒袜命中；连裤袜/中筒/短袜/堆堆袜跳过）
- 证据清单解析与代码侧判定（袜口/裸露大腿/连续到腰/裆部相连/靴筒）
- 各判定下的改写语义（连裤袜降级/无袜子删除/过膝袜保持）
- 不确定 / 校验失败：深色/肤色保守降级为连裤袜，其它颜色丢弃过膝袜
- 无风险袜类时不触发裁剪
"""

from app.services.ai_service import sock_verify
from app.services.ai_service.sock_verify import (
    _parse_verdict,
    derive_sock_verdict,
    find_risky_sock_types,
    maybe_verify_socks,
    parse_sock_evidence,
)

MODEL_CFG = {"timeout": 30, "num_predict": 512, "num_ctx": 8192}

TAGS_BLACK_KNEE = {
    "items": [
        {"type": "黑色过膝袜", "color": "黑色", "features": []},
        {"type": "百褶短裙", "color": "黑色", "features": []},
    ]
}
TAGS_SAFE_ONLY = {
    "items": [
        {"type": "黑色连裤袜", "color": "黑色", "features": []},
        {"type": "白色堆堆袜", "color": "白色", "features": []},
        {"type": "黑色吊带袜", "color": "黑色", "features": []},
    ]
}


def test_find_risky_hits_knee_thigh_ankle():
    """过膝袜/大腿袜/长筒袜命中；安全袜类不命中。"""
    assert find_risky_sock_types(TAGS_BLACK_KNEE) == ["黑色过膝袜"]
    assert find_risky_sock_types(
        {"items": [{"type": "白色大腿袜", "color": "白色", "features": []}]}
    ) == ["白色大腿袜"]
    assert find_risky_sock_types(
        {"items": [{"type": "黑色长筒袜", "color": "黑色", "features": []}]}
    ) == ["黑色长筒袜"]
    # 安全袜类：连裤/中筒/短袜/堆堆/吊带袜 不触发
    assert find_risky_sock_types(TAGS_SAFE_ONLY) == []


def test_parse_verdict():
    """验证答案解析：合法值通过，脏输出/越界词返回 None（保守保持原样）。"""
    assert _parse_verdict('{"sock": "连裤袜"}') == "连裤袜"
    assert _parse_verdict('{"sock":"无袜子"}') == "无袜子"
    assert _parse_verdict('{"sock": "不确定"}') == "不确定"
    assert _parse_verdict("不好意思，我看图后觉得是连裤袜") is None
    assert _parse_verdict('{"sock": "水手服"}') is None
    assert _parse_verdict("") is None


async def _verify(monkeypatch, verdict: str):
    """构造 maybe_verify_socks 调用：裁剪与定向模型调用打桩。"""
    async def _fake_crop(_file, *_a, **_k):
        return "crop-base64"

    async def _fake_call(_img, _prompt, _cfg, _size, _iid, _model):
        return f'{{"sock": "{verdict}"}}'

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _fake_crop)
    monkeypatch.setattr(
        "app.services.ai_service.analyze._call_ollama_vision", _fake_call
    )
    return await maybe_verify_socks("images/x.jpg", TAGS_BLACK_KNEE, MODEL_CFG, "m", "insp-1")


async def test_verdict_pantyhose_downgrades(monkeypatch):
    """判定连裤袜 → 黑色过膝袜 改写为 黑色连裤袜。"""
    out = await _verify(monkeypatch, "连裤袜")
    types = [it["type"] for it in out["items"]]
    assert types == ["黑色连裤袜", "百褶短裙"]


async def test_verdict_no_sock_removes_item(monkeypatch):
    """判定无袜子 → 删除该袜类 item（保留其他单品）。"""
    out = await _verify(monkeypatch, "无袜子")
    assert [it["type"] for it in out["items"]] == ["百褶短裙"]


async def test_verdict_knee_keeps_original(monkeypatch):
    """判定过膝袜（确认膝上袜口证据）→ 保持原样。"""
    out = await _verify(monkeypatch, "过膝袜")
    assert [it["type"] for it in out["items"]] == ["黑色过膝袜", "百褶短裙"]


async def test_verdict_uncertain_downgrades_black_to_tights(monkeypatch):
    """判定不确定 → 深色高风险过膝袜保守降级为连裤袜，不保留错误细分。"""
    out = await _verify(monkeypatch, "不确定")
    assert [it["type"] for it in out["items"]] == ["黑色连裤袜", "百褶短裙"]


def test_verdict_uncertain_drops_white_overknee():
    """非深色/肤色的过膝袜证据不足时丢弃袜类单品（不乱归类）。"""
    data = {
        "items": [
            {"type": "白色过膝袜", "color": "白色"},
            {"type": "百褶短裙", "color": "白色"},
        ]
    }
    out = sock_verify.apply_sock_verdict(data, "不确定", "insp")
    assert [it["type"] for it in out["items"]] == ["百褶短裙"]


async def test_verify_call_failure_downgrades_black(monkeypatch):
    """定向调用抛错 → 不阻断分析，深色过膝袜按保守规则降级为连裤袜。"""

    async def _fake_crop(_file, *_a, **_k):
        return "crop-base64"

    async def _fake_call(*_a, **_k):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _fake_crop)
    monkeypatch.setattr(
        "app.services.ai_service.analyze._call_ollama_vision", _fake_call
    )
    out = await maybe_verify_socks(
        "images/x.jpg", TAGS_BLACK_KNEE, MODEL_CFG, "m", "insp-1"
    )
    assert [it["type"] for it in out["items"]] == ["黑色连裤袜", "百褶短裙"]


async def test_no_risky_socks_skips_crop(monkeypatch):
    """无风险袜类：不裁剪、不调用验证，直接返回原数据。"""
    called = False

    async def _fake_crop(*_a, **_k):
        nonlocal called
        called = True
        return "crop-base64"

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _fake_crop)
    out = await maybe_verify_socks(
        "images/x.jpg", TAGS_SAFE_ONLY, MODEL_CFG, "m", "insp-1"
    )
    assert out is TAGS_SAFE_ONLY
    assert called is False


def test_evidence_overknee_requires_cuff_and_bare_thigh():
    """只有明确膝上袜口 + 袜口上方裸露大腿证据才判过膝袜。"""
    payload = parse_sock_evidence(
        '{"sock":"过膝袜","boot_shaft_cover":false,"cuff_visible":true,'
        '"cuff_position":"above_knee","bare_thigh_above_cuff":true,'
        '"continuous_to_waist":false,"crotch_connected":false,"confidence":0.9}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "过膝袜"

    # 模型口头说 overknee，但证据显示无袜口且连续到腰 → 连裤袜
    payload = parse_sock_evidence(
        '{"sock":"过膝袜","boot_shaft_cover":false,"cuff_visible":false,'
        '"cuff_position":"unknown","bare_thigh_above_cuff":false,'
        '"continuous_to_waist":true,"crotch_connected":true,"confidence":0.9}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "连裤袜"


def test_evidence_no_cuff_no_continuity_is_uncertain():
    """声称过膝袜但既无袜口证据也无连体证据 → 不确定（触发保守降级）。"""
    payload = parse_sock_evidence(
        '{"sock":"过膝袜","cuff_visible":false,"cuff_position":"unknown",'
        '"bare_thigh_above_cuff":false,"continuous_to_waist":false,'
        '"crotch_connected":false,"confidence":0.8}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "不确定"


def test_evidence_fields_all_null_not_treated_as_legacy():
    """新格式证据字段全为 null 时不能退化成旧格式直接相信 sock=过膝袜。"""
    payload = parse_sock_evidence(
        '{"sock":"过膝袜","cuff_visible":null,"cuff_position":null,'
        '"bare_thigh_above_cuff":null,"continuous_to_waist":null,"confidence":null}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "不确定"
    assert _parse_verdict(
        '{"sock":"过膝袜","cuff_visible":null,"cuff_position":null,'
        '"bare_thigh_above_cuff":null,"continuous_to_waist":null,"confidence":null}'
    ) == "不确定"


def test_evidence_format_requires_support_for_long_sock_and_tights():
    """新证据格式下，长筒袜必须有膝下袜口、连裤袜必须有连续/裆部证据。"""
    payload = parse_sock_evidence(
        '{"sock":"长筒袜","cuff_visible":false,"cuff_position":"unknown",'
        '"continuous_to_waist":false,"crotch_connected":false,"confidence":0.9}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "不确定"

    payload = parse_sock_evidence(
        '{"sock":"连裤袜","cuff_visible":false,"cuff_position":"unknown",'
        '"continuous_to_waist":false,"crotch_connected":false,"confidence":0.9}'
    )
    assert payload is not None
    assert derive_sock_verdict(payload) == "不确定"


def test_evidence_other_verdicts():
    """膝下袜口→长筒袜；大腿根袜口→大腿袜；靴筒覆盖→无袜子；低置信→不确定。"""
    assert (
        derive_sock_verdict(
            parse_sock_evidence(
                '{"sock":"长筒袜","cuff_visible":true,"cuff_position":"below_knee",'
                '"bare_thigh_above_cuff":false,"confidence":0.9}'
            )
        )
        == "长筒袜"
    )
    assert (
        derive_sock_verdict(
            parse_sock_evidence(
                '{"sock":"大腿袜","cuff_visible":true,"cuff_position":"near_hip",'
                '"bare_thigh_above_cuff":true,"confidence":0.9}'
            )
        )
        == "大腿袜"
    )
    assert (
        derive_sock_verdict(
            parse_sock_evidence(
                '{"sock":"无袜子","boot_shaft_cover":true,"cuff_visible":false,'
                '"continuous_to_waist":false,"confidence":0.9}'
            )
        )
        == "无袜子"
    )
    assert (
        derive_sock_verdict(
            parse_sock_evidence(
                '{"sock":"过膝袜","cuff_visible":true,"cuff_position":"above_knee",'
                '"bare_thigh_above_cuff":true,"confidence":0.2}'
            )
        )
        == "不确定"
    )


async def test_evidence_uncertain_payload_downgrades(monkeypatch):
    """证据字段存在但证据不足：不保留过膝袜，深色降级为连裤袜。"""

    async def _fake_crop(_file, *_a, **_k):
        return "crop"

    async def _fake_call(*_a, **_k) -> str:
        return (
            '{"sock":"过膝袜","boot_shaft_cover":false,"cuff_visible":false,'
            '"cuff_position":"unknown","bare_thigh_above_cuff":false,'
            '"continuous_to_waist":false,"crotch_connected":false,"confidence":0.8}'
        )

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _fake_crop)
    monkeypatch.setattr(
        "app.services.ai_service.analyze._call_ollama_vision", _fake_call
    )
    out = await maybe_verify_socks(
        "images/x.jpg", TAGS_BLACK_KNEE, MODEL_CFG, "m", "insp-1"
    )
    assert [it["type"] for it in out["items"]] == ["黑色连裤袜", "百褶短裙"]
