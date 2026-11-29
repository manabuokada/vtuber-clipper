"""通信障害時の 0 件上書き防止・タイムアウト時アラート通知・例外耐性強化（Issue #44）のユニットテスト。"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.discovery import capture_evidence as ce  # noqa: E402
from scripts.discovery import check_clip_saturation as ccs  # noqa: E402
from scripts.discovery import discover_candidates as dc  # noqa: E402
from scripts.production import build_shorts as bs  # noqa: E402
from scripts.production import render_clips as rc  # noqa: E402


def test_check_one_preserves_existing_saturation_on_network_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """検索失敗・タイムアウト時に既存の clip_saturation が 0 件で上書き破壊されず保持されること。"""
    monkeypatch.setattr(ccs, "flat_yt_search", lambda q, limit=25, timeout=30: ([], f"timeout (30s): {q}"))
    cand = {
        "id": "UC_SAMPLE_00000000000001",
        "name": "サンプルV",
        "handle": "@sample_v",
        "clip_tag": "#サンプル切り抜き",
        "clip_saturation": {
            "checked_at": "2026-11-28T00:00:00+09:00",
            "threshold": 10,
            "third_party_clip_count": 12,
            "self_clip_count": 2,
            "status": "saturated_exclude",
            "yt_search_url": "https://www.youtube.com/results?search_query=sample",
            "x_search_url": "https://x.com/search?q=sample&f=live",
            "sample_third_party_clips": [],
        },
    }

    updated, err = ccs.check_one(cand, threshold=10)

    assert err is not None and "timeout" in err
    # 既存の 12 件・除外推奨ステータスが 0 件で上書きされず保持されていること
    assert updated["clip_saturation"]["third_party_clip_count"] == 12
    assert updated["clip_saturation"]["status"] == "saturated_exclude"
    assert "timeout" in updated["clip_saturation"]["last_check_error"]


def test_check_one_marks_first_time_failure_as_check_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """初回チェックで通信失敗した場合、blue_ocean_ok (0件) ではなく check_failed (None) として記録されること。"""
    monkeypatch.setattr(ccs, "flat_yt_search", lambda q, limit=25, timeout=30: ([], "yt-dlp error (exit 1): network"))
    cand = {
        "id": "UC_SAMPLE_00000000000002",
        "name": "新規サンプルV",
        "handle": "@new_sample_v",
        "clip_tag": None,
    }

    updated, err = ccs.check_one(cand, threshold=10)

    assert err is not None
    assert updated["clip_saturation"]["status"] == "check_failed"
    assert updated["clip_saturation"]["third_party_clip_count"] is None


def test_notify_saturation_failures_sends_single_aggregated_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    """競合チェックで複数件失敗しても 1 通の集約アラートのみ送信され、失敗 0 件時は送信されないこと。"""
    mock_alert = MagicMock(return_value=True)
    monkeypatch.setattr(ccs, "send_alert", mock_alert)
    webhook = "https://discord.com/api/webhooks/111/dummy_token"

    # 失敗 0 件時は送信されないこと
    assert ccs.notify_saturation_failures([], total_targets=3, alert_url=webhook) is False
    mock_alert.assert_not_called()

    # 一部失敗時は warning で 1 通送信されること
    ok = ccs.notify_saturation_failures(
        [("サンプルA (@a)", "timeout (30s)")],
        total_targets=3,
        alert_url=webhook,
    )
    assert ok is True
    mock_alert.assert_called_once()
    assert mock_alert.call_args.kwargs["severity"] == "warning"

    # 全件失敗時は error で送信されること
    mock_alert.reset_mock()
    ok_all = ccs.notify_saturation_failures(
        [("サンプルA (@a)", "timeout (30s)"), ("サンプルB (@b)", "timeout (30s)")],
        total_targets=2,
        alert_url=webhook,
    )
    assert ok_all is True
    assert mock_alert.call_args.kwargs["severity"] == "error"


def test_discover_flat_search_timeout_and_alert_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    """discover_candidates.flat_search がタイムアウト時にクラッシュせずエラーを返し、集約アラート送信できること。"""
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["yt-dlp"], timeout=45)

    monkeypatch.setattr(dc.subprocess, "run", raise_timeout)
    items, err = dc.flat_search("ytsearch10:テスト", timeout=45)

    assert items == []
    assert err is not None and "timeout (45s)" in err

    mock_alert = MagicMock(return_value=True)
    monkeypatch.setattr(dc, "send_alert", mock_alert)
    sent = dc.notify_search_failures(
        [("ytsearch10:テスト", err)],
        total_queries=1,
        alert_url="https://discord.com/api/webhooks/111/dummy_token",
    )
    assert sent is True
    mock_alert.assert_called_once()
    assert mock_alert.call_args.kwargs["severity"] == "error"


def test_capture_one_handles_invalid_json_without_crashing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """capture_evidence.capture_one が yt-dlp の不正 JSON 出力時に例外終了せず error 辞書を返すこと。"""
    monkeypatch.setattr(ce, "EVIDENCE_ROOT", tmp_path)
    monkeypatch.setattr(
        ce.subprocess,
        "run",
        lambda *_a, **_kw: MagicMock(returncode=0, stdout="{invalid json", stderr=""),
    )
    cand = {
        "id": "UC_SAMPLE_00000000000003",
        "name": "壊れJSON検証V",
        "sample_video": {"url": "https://www.youtube.com/watch?v=VID00000001"},
    }

    res = ce.capture_one(cand)
    assert "error" in res and "invalid JSON" in res["error"]


def test_build_shorts_get_duration_raises_clear_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """build_shorts.get_duration が ffprobe 失敗時に原因付きの RuntimeError を送出すること。"""
    monkeypatch.setattr(
        bs.subprocess,
        "run",
        lambda *_a, **_kw: MagicMock(returncode=1, stdout="", stderr="No such file or directory"),
    )
    with pytest.raises(RuntimeError, match="ffprobe による動画長取得に失敗しました"):
        bs.get_duration(Path("missing_sample.mp4"))


def test_render_clips_generate_thumbnail_handles_quotes_and_commas(tmp_path: Path) -> None:
    """render_clips.generate_thumbnail が単一引用符・カンマ・特殊記号入り見出し（It's, OK 等）でも正常生成できること。"""
    sanitized = rc.sanitize_drawtext("It's, OK\n2行目\x00")
    assert sanitized == "It's, OK 2行目"

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg が未インストールのため実サムネイル生成確認をスキップ")

    raw_mp4 = tmp_path / "dummy.mp4"
    gen = subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(raw_mp4), "-loglevel", "error",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert gen.returncode == 0, gen.stderr

    thumb_jpg = tmp_path / "thumbnail.jpg"
    ok, err = rc.generate_thumbnail(
        raw_mp4,
        thumb_jpg,
        headline="It's, OK: [テスト]; \\完了\n2行目",
        font_path=rc.get_jp_font(),
        mid_s=0.2,
    )
    assert ok is True, f"thumbnail generation failed: {err}"
    assert thumb_jpg.exists() and thumb_jpg.stat().st_size > 0
