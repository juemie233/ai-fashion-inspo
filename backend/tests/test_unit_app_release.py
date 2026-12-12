"""应用内更新接口（/api/app/release 与 /api/app/download）。

覆盖：清单缺失/损坏/字段不全 → 404；正常读取；APK 存在/缺失；版本号路径穿越被拒。
用临时目录替换模块常量，不碰真实 storage。
"""

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.routers import app_release


@pytest.fixture
def release_env(tmp_path, monkeypatch):
    """把发布清单与 APK 目录都指到 tmp_path。"""
    release_file = tmp_path / 'app_release.json'
    apk_dir = tmp_path / 'app_release'
    apk_dir.mkdir()
    monkeypatch.setattr(app_release, 'RELEASE_FILE', release_file)
    monkeypatch.setattr(app_release, 'APK_DIR', apk_dir)
    return release_file, apk_dir


def write_release(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def test_load_release_missing_file_returns_404(release_env):
    with pytest.raises(HTTPException) as exc:
        app_release._load_release()
    assert exc.value.status_code == 404
    assert '未配置发布信息' in exc.value.detail


def test_load_release_broken_json_returns_404(release_env):
    release_file, _ = release_env
    release_file.write_text('{not-json', encoding='utf-8')
    with pytest.raises(HTTPException) as exc:
        app_release._load_release()
    assert exc.value.status_code == 404


def test_load_release_requires_version_and_code(release_env):
    release_file, _ = release_env
    write_release(release_file, {'version': '0.10.0'})
    with pytest.raises(HTTPException):
        app_release._load_release()


def test_load_release_ok(release_env):
    release_file, _ = release_env
    write_release(
        release_file,
        {
            'version': '0.10.0',
            'version_code': 35,
            'notes': '  修复若干问题  ',
            'released_at': '2026-12-11',
        },
    )
    data = app_release._load_release()
    assert data['version'] == '0.10.0'
    assert data['version_code'] == 35
    assert data['notes'] == '修复若干问题'


@pytest.mark.asyncio
async def test_latest_release_reports_apk_availability(release_env):
    release_file, apk_dir = release_env
    write_release(release_file, {'version': '0.10.0', 'version_code': 35})

    # 没有 APK：download_url 仍给出，但 apk_available=False
    data = await app_release.latest_release()
    assert data['download_url'] == '/api/app/download?version=0.10.0'
    assert data['apk_available'] is False

    # 放入按版本命名的 APK → True
    (apk_dir / 'fashion-inspo-0.10.0.apk').write_bytes(b'apk')
    data = await app_release.latest_release()
    assert data['apk_available'] is True


def test_apk_for_requires_exact_version(release_env):
    _, apk_dir = release_env
    assert app_release._apk_for('9.9.9') is None

    (apk_dir / 'old.apk').write_bytes(b'1')
    # 请求了具体版本但文件不匹配：必须 404，不能偷偷回退到旧版本
    assert app_release._apk_for('9.9.9') is None
    assert app_release._latest_apk() == apk_dir / 'old.apk'


@pytest.mark.asyncio
async def test_download_rejects_path_traversal(release_env):
    release_file, _ = release_env
    write_release(release_file, {'version': '0.10.0', 'version_code': 35})

    for bad in ('../secret', '..\\secret', 'a/b'):
        with pytest.raises(HTTPException) as exc:
            await app_release.download_apk(version=bad)
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_download_404_when_apk_missing(release_env):
    release_file, _ = release_env
    write_release(release_file, {'version': '0.10.0', 'version_code': 35})

    with pytest.raises(HTTPException) as exc:
        await app_release.download_apk(version=None)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_download_returns_file(release_env):
    release_file, apk_dir = release_env
    write_release(release_file, {'version': '0.10.0', 'version_code': 35})
    apk = apk_dir / 'fashion-inspo-0.10.0.apk'
    apk.write_bytes(b'apk-bytes')

    resp = await app_release.download_apk(version=None)
    assert Path(resp.path) == apk
    assert resp.media_type == 'application/vnd.android.package-archive'


@pytest.mark.asyncio
async def test_download_explicit_version_does_not_fallback(release_env):
    """旧 APK 存在时请求新版本也必须 404，避免用户下载到错误版本。"""
    _, apk_dir = release_env
    (apk_dir / 'fashion-inspo-0.9.0.apk').write_bytes(b'old')

    with pytest.raises(HTTPException) as exc:
        await app_release.download_apk(version='0.10.0')
    assert exc.value.status_code == 404
