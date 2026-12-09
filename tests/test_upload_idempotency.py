"""scripts/publish/upload_youtube.py の二重アップロード防止・例外処理・メタデータ検証のユニットテスト。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.publish import upload_youtube  # noqa: E402


def test_parse_bool_flag_and_load_raw_metadata(tmp_path: Path) -> None:
    """madeForKids='false' が False に解釈され、破損 JSON / 必須キー欠落が ValueError になることを確認する。"""
    assert upload_youtube.parse_bool_flag("false") is False
    assert upload_youtube.parse_bool_flag("FALSE") is False
    assert upload_youtube.parse_bool_flag("true") is True
    assert upload_youtube.parse_bool_flag(False) is False
    assert upload_youtube.parse_bool_flag(True) is True

    meta_ok = tmp_path / "ok.json"
    meta_ok.write_text(
        json.dumps({"title": "テスト", "description": "説明", "madeForKids": "false"}),
        encoding="utf-8",
    )
    loaded = upload_youtube.load_raw_metadata(meta_ok)
    assert loaded["madeForKids"] is False

    meta_broken = tmp_path / "broken.json"
    meta_broken.write_text("{invalid json", encoding="utf-8")
    with pytest.raises(ValueError, match="読み込みに失敗"):
        upload_youtube.load_raw_metadata(meta_broken)

    meta_missing = tmp_path / "missing.json"
    meta_missing.write_text(json.dumps({"title": "タイトルのみ"}), encoding="utf-8")
    with pytest.raises(ValueError, match="description"):
        upload_youtube.load_raw_metadata(meta_missing)


def test_upload_video_retries_marker_and_thumbnail_failure(tmp_path: Path, monkeypatch) -> None:
    """next_chunk(num_retries=5) が呼ばれ、サムネイル失敗時でも video_id とマーカーが保持されることを確認する。"""
    video_path = tmp_path / "edited_shorts.mp4"
    video_path.write_bytes(b"dummy video bytes")
    thumb_path = tmp_path / "thumb.jpg"
    thumb_path.write_bytes(b"dummy jpg")
    marker_path = upload_youtube.get_upload_marker_path(video_path)

    captured_retries: list[int] = []
    captured_body: dict = {}

    class FakeInsertReq:
        def next_chunk(self, num_retries=0):
            captured_retries.append(num_retries)
            return None, {"id": "vid_abc123"}

    class FakeVideos:
        def insert(self, part, body, media_body):
            captured_body.update(body)
            return FakeInsertReq()

    class FakeThumbnails:
        def set(self, videoId, media_body):
            raise RuntimeError("network timeout on thumbnail")

    class FakeYouTube:
        def videos(self):
            return FakeVideos()

        def thumbnails(self):
            return FakeThumbnails()

    monkeypatch.setattr(upload_youtube, "MediaFileUpload", lambda *a, **kw: object())

    vid = upload_youtube.upload_video(
        FakeYouTube(),
        video_path,
        {"title": "テスト動画", "description": "概要", "madeForKids": "false"},
        thumb_path,
        marker_path=marker_path,
        idempotency_key="key123",
        channel_id="UCdest",
    )
    assert vid == "vid_abc123"
    assert captured_retries == [5]
    assert captured_body["status"]["selfDeclaredMadeForKids"] is False
    saved = upload_youtube.read_upload_marker(marker_path)
    assert saved is not None
    assert saved["video_id"] == "vid_abc123"
    assert saved["idempotency_key"] == "key123"


def test_main_skips_when_marker_exists_and_alerts_on_connection_error(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """マーカー存在時は再アップロードをスキップし、ConnectionError 時はアラート通知されることを確認する。"""
    video_path = tmp_path / "edited_shorts.mp4"
    video_path.write_bytes(b"dummy video")
    meta_path = tmp_path / "metadata.json"
    meta_path.write_text(
        json.dumps(
            {
                "title": "テスト動画 #Shorts",
                "description": "元配信: https://www.youtube.com/watch?v=abc12345678\n※削除依頼はこちら https://example.com",
                "tags": ["Shorts"],
                "privacyStatus": "private",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    token_path = tmp_path / "token.json"
    token_path.write_text("{}", encoding="utf-8")
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "version: 1\ncontact:\n  url: https://example.com\n  require_on_upload: false\n",
        encoding="utf-8",
    )
    channels_path = tmp_path / "channels.yaml"
    channels_path.write_text("version: 1\nchannels: []\n", encoding="utf-8")

    upload_calls: list[int] = []
    alerts: list[str] = []

    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", tmp_path / "upload_config.json")
    monkeypatch.setattr(upload_youtube, "get_authenticated_service", lambda *a, **kw: object())
    monkeypatch.setattr(upload_youtube, "check_channel_lock", lambda *a, **kw: ("UCdest", "DestCh"))
    monkeypatch.setattr(upload_youtube, "send_alert", lambda url, **kw: alerts.append(kw["title"]))

    # 1. マーカー存在時はスキップされ upload_video は呼ばれない
    marker_path = upload_youtube.get_upload_marker_path(video_path)
    upload_youtube.write_upload_marker(
        marker_path,
        video_id="vid_existing",
        idempotency_key="k1",
        channel_id="UCdest",
        video_path=video_path,
        title="テスト動画 #Shorts",
        privacy="private",
    )
    monkeypatch.setattr(upload_youtube, "upload_video", lambda *a, **kw: upload_calls.append(1))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upload_youtube.py",
            "--video",
            str(video_path),
            "--meta",
            str(meta_path),
            "--token",
            str(token_path),
            "--settings",
            str(settings_path),
            "--channels",
            str(channels_path),
            "--no-notify",
        ],
    )
    upload_youtube.main()
    assert upload_calls == []
    assert "スキップ" in capsys.readouterr().out

    # 2. マーカー削除後に ConnectionError が起きた場合、send_alert が呼ばれ exit(1)
    marker_path.unlink()

    def raise_conn_err(*a, **kw):
        raise ConnectionError("connection reset by peer")

    monkeypatch.setattr(upload_youtube, "upload_video", raise_conn_err)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upload_youtube.py",
            "--video",
            str(video_path),
            "--meta",
            str(meta_path),
            "--token",
            str(token_path),
            "--settings",
            str(settings_path),
            "--channels",
            str(channels_path),
            "--alert-url",
            "https://discord.com/api/webhooks/1/tok",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        upload_youtube.main()
    assert exc.value.code == 1
    assert len(alerts) == 1
    assert "アップロードエラー" in alerts[0]


def test_cleanup_skipped_when_marker_missing(tmp_path: Path, monkeypatch, capsys) -> None:
    """マーカー保存に失敗した場合は --cleanup で動画ファイルが削除されないことを確認する。"""
    video_path = tmp_path / "edited_shorts.mp4"
    video_path.write_bytes(b"dummy video")
    meta_path = tmp_path / "metadata.json"
    meta_path.write_text(
        json.dumps(
            {
                "title": "テスト動画 #Shorts",
                "description": "元配信: https://www.youtube.com/watch?v=abc12345678",
                "tags": ["Shorts"],
                "privacyStatus": "private",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    token_path = tmp_path / "token.json"
    token_path.write_text("{}", encoding="utf-8")
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "version: 1\ncontact:\n  url: https://example.com\n  require_on_upload: false\n",
        encoding="utf-8",
    )
    channels_path = tmp_path / "channels.yaml"
    channels_path.write_text("version: 1\nchannels: []\n", encoding="utf-8")

    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", tmp_path / "upload_config.json")
    monkeypatch.setattr(upload_youtube, "get_authenticated_service", lambda *a, **kw: object())
    monkeypatch.setattr(upload_youtube, "check_channel_lock", lambda *a, **kw: ("UCdest", "DestCh"))
    # マーカーを書かずに video_id だけ返す（マーカー保存失敗を模擬）
    monkeypatch.setattr(upload_youtube, "upload_video", lambda *a, **kw: "vid_no_marker")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upload_youtube.py",
            "--video",
            str(video_path),
            "--meta",
            str(meta_path),
            "--token",
            str(token_path),
            "--settings",
            str(settings_path),
            "--channels",
            str(channels_path),
            "--no-notify",
            "--cleanup",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        upload_youtube.main()
    assert exc.value.code == 1
    assert video_path.exists()
    err = capsys.readouterr().err
    assert "--cleanup をスキップ" in err
    assert "完了マーカーの保存検証に失敗" in err
