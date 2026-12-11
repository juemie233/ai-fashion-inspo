"""抖音作品页浏览器兜底解析测试（纯函数，不启动浏览器）。"""

from app.services.f2.browser import _parse_cookie, parse_detail_payload


def test_parse_detail_payload_public_author():
    payload = {
        "aweme_detail": {
            "aweme_id": "123",
            "author": {
                "sec_uid": "MS4wLjABAAAA_test",
                "nickname": "测试作者",
                "ip_location": "浙江",
            },
        }
    }
    result = parse_detail_payload(payload)
    assert result["ok"] is True
    assert result["sec_user_id"] == "MS4wLjABAAAA_test"
    assert result["nickname"] == "测试作者"
    assert result["ip_location"] == "浙江"
    assert result["source"] == "browser"


def test_parse_detail_payload_private_work():
    payload = {
        "aweme_detail": None,
        "filter_detail": {"filter_reason": "status_self_see"},
        "status_code": 0,
    }
    result = parse_detail_payload(payload)
    assert result["ok"] is False
    assert result["filter_reason"] == "status_self_see"
    assert "仅作者自己可见" in result["reason"]


def test_parse_detail_payload_deleted_work():
    result = parse_detail_payload(
        {"aweme_detail": None, "filter_detail": {"filter_reason": "status_deleted"}}
    )
    assert result["ok"] is False
    assert "删除" in result["reason"]


def test_parse_cookie_keeps_equals_in_value():
    cookies = _parse_cookie("a=1; b=foo=bar; ; c=3")
    by_name = {c["name"]: c["value"] for c in cookies}
    assert by_name == {"a": "1", "b": "foo=bar", "c": "3"}
    assert all(c["domain"] == ".douyin.com" for c in cookies)
