"""見どころ解析・ショート生成ユーティリティ・YouTube 投稿安全機構のユニットテスト（Issue #2）。"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.production import analyze_highlights as ah  # noqa: E402
from scripts.production import build_shorts as bs  # noqa: E402
from scripts.publish import upload_youtube as uy  # noqa: E402


@pytest.mark.parametrize(
    ("text", "expected_hit"),
    [
        ("来月5月10日にコラボカフェ開催決定しました！", True),
        ("グッズ販売とチケット予約開始のお知らせです", True),
        ("2026年12月24日のイベント告知はこちら", True),
        ("朝ごはんにパンを食べたけどカフェインが効かない雑談", False),
        ("ホラーゲームで絶叫して椅子から落ちたシーン", False),
    ],
)
def test_time_sensitive_regex_detection(text: str, expected_hit: bool) -> None:
    """時限・告知 PR ワード検出（TIME_SENSITIVE_RE）が告知系のみを検知し通常雑談を誤検知しないこと。"""
    matched = bool(ah.TIME_SENSITIVE_RE.search(text))
    assert matched is expected_hit


def test_stale_archive_penalizes_time_sensitive_peak_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """過去アーカイブでは時限ワードを含む見どころが 0.2 倍へ減点され、タイムレスな見どころが上位に来ること。"""
    old_date = (date.today() - timedelta(days=30)).strftime("%Y%m%d")
    fresh_date = (date.today() - timedelta(days=2)).strftime("%Y%m%d")

    vtt_content = (
        "WEBVTT\n\n"
        "00:01:00.000 --> 00:01:10.000\n"
        "来週イベント開催とチケット予約開始の告知です\n\n"
        "00:05:00.000 --> 00:05:10.000\n"
        "料理中にフライパンを落として大爆笑した雑談\n"
    )
    chat_lines = [
        # 60 秒付近（告知ピーク：チャット件数は多いが時限ワードあり）
        *[
            json.dumps(
                {
                    "replayChatItemAction": {
                        "videoOffsetTimeMsec": str((62 + i) * 1000),
                        "actions": [{"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {"message": {"runs": [{"text": "すごい！"}]}}}}}],
                    }
                },
                ensure_ascii=False,
            )
            for i in range(6)
        ],
        # 300 秒付近（通常雑談ピーク：件数はやや少ないがタイムレス）
        *[
            json.dumps(
                {
                    "replayChatItemAction": {
                        "videoOffsetTimeMsec": str((302 + i) * 1000),
                        "actions": [{"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {"message": {"runs": [{"text": "草"}]}}}}}],
                    }
                },
                ensure_ascii=False,
            )
            for i in range(3)
        ],
    ]

    def fake_subprocess_run(cmd, **_kwargs):
        out_prefix = Path(cmd[cmd.index("-o") + 1])
        out_prefix.parent.mkdir(parents=True, exist_ok=True)
        (out_prefix.parent / "source.ja.vtt").write_text(vtt_content, encoding="utf-8")
        (out_prefix.parent / "source.live_chat.json").write_text("\n".join(chat_lines) + "\n", encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ah, "WORK_DIR", tmp_path)
    monkeypatch.setattr(ah.subprocess, "run", fake_subprocess_run)

    channel = {
        "id": "UC_TEST_SCORE_00000000",
        "name": "スコア検証VTuber",
        "handle": "@score_test",
        "channel_url": "https://www.youtube.com/channel/UC_TEST_SCORE_00000000",
        "guideline_source": "https://www.youtube.com/watch?v=VID_STALE_1",
    }

    # 1) 30 日前の過去アーカイブ：時限ワード付きピークが減点され、通常雑談ピークが 1 位になること
    monkeypatch.setattr(
        ah,
        "fetch_video_meta",
        lambda _url: {"id": "VID_STALE_1", "title": "過去配信", "upload_date": old_date, "duration": 1800},
    )
    stale_res = ah.process_channel(channel, override_url="https://www.youtube.com/watch?v=VID_STALE_1", stale_days=14)
    assert stale_res["is_stale_archive"] is True
    assert len(stale_res["peaks"]) == 2
    assert stale_res["peaks"][0]["stale_promo_risk"] is False
    assert stale_res["peaks"][1]["stale_promo_risk"] is True
    assert stale_res["peaks"][1]["effective_score"] == round(stale_res["peaks"][1]["score"] * 0.2, 1)

    # 2) 2 日前の新着配信：時限ワードがあっても過去配信扱いでないため減点されず高スコア側が 1 位になること
    monkeypatch.setattr(
        ah,
        "fetch_video_meta",
        lambda _url: {"id": "VID_FRESH_1", "title": "新着配信", "upload_date": fresh_date, "duration": 1800},
    )
    fresh_res = ah.process_channel(channel, override_url="https://www.youtube.com/watch?v=VID_FRESH_1", stale_days=14)
    assert fresh_res["is_stale_archive"] is False
    assert fresh_res["peaks"][0]["time_sensitive_warning"] is True
    assert fresh_res["peaks"][0]["stale_promo_risk"] is False
    assert fresh_res["peaks"][0]["effective_score"] == round(fresh_res["peaks"][0]["score"], 1)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1行目\n2行目", r"1行目\N2行目"),
        ("1行目\r\n2行目", r"1行目\N2行目"),
        ("YAMLエスケープ\u0085改行", r"YAMLエスケープ\N改行"),
        ("混在\nA\r\nB\u0085C", r"混在\NA\NB\NC"),
    ],
)
def test_normalize_ass_text_converts_newlines_and_nel(raw: str, expected: str) -> None:
    """build_shorts.normalize_ass_text が LF / CRLF / U+0085 (NEL) をすべて ASS 改行 \\N へ正規化すること。"""
    assert bs.normalize_ass_text(raw) == expected


def test_map_time_converts_intervals_and_speed() -> None:
    """build_shorts.map_time が無音カット後の複数区間と倍速再生を正確にタイムライン変換すること。"""
    intervals = [(10.0, 14.0), (16.0, 20.0)]  # 有効長: 4s + 4s = 8s
    speed = 2.0

    # 最初の区間開始前 -> 0.0s
    assert bs.map_time(8.0, intervals, speed) == pytest.approx(0.0)
    # 最初の区間の中間 (12.0s -> 経過 2.0s / 2.0 = 1.0s)
    assert bs.map_time(12.0, intervals, speed) == pytest.approx(1.0)
    # 無音ギャップ中 (15.0s -> 第1区間終了点 4.0s / 2.0 = 2.0s)
    assert bs.map_time(15.0, intervals, speed) == pytest.approx(2.0)
    # 第2区間の中間 (18.0s -> 4.0s + 2.0s = 6.0s / 2.0 = 3.0s)
    assert bs.map_time(18.0, intervals, speed) == pytest.approx(3.0)
    # 全区間終端以降 -> 8.0s / 2.0 = 4.0s
    assert bs.map_time(25.0, intervals, speed) == pytest.approx(4.0)


def test_check_channel_lock_blocks_mismatched_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """upload_youtube.check_channel_lock がロック済みチャンネルと不一致時に sys.exit(1) で誤爆防止停止すること。"""
    cfg_path = tmp_path / "upload_config.json"
    cfg_path.write_text(
        json.dumps({"allowed_channel_id": "UC_ALLOWED_CHANNEL_01", "allowed_channel_title": "許可チャンネル"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(uy, "CONFIG_PATH", cfg_path)

    def _make_fake_youtube(ch_id: str, ch_title: str) -> MagicMock:
        yt = MagicMock()
        yt.channels.return_value.list.return_value.execute.return_value = {
            "items": [{"id": ch_id, "snippet": {"title": ch_title}}]
        }
        return yt

    # 一致する場合は正常通過すること
    ok_id, ok_title = uy.check_channel_lock(_make_fake_youtube("UC_ALLOWED_CHANNEL_01", "許可チャンネル"))
    assert (ok_id, ok_title) == ("UC_ALLOWED_CHANNEL_01", "許可チャンネル")

    # 不一致の場合は誤爆防止で SystemExit(1) となること
    with pytest.raises(SystemExit) as exc_info:
        uy.check_channel_lock(_make_fake_youtube("UC_WRONG_CHANNEL_99", "別アカウントチャンネル"))
    assert exc_info.value.code == 1


@pytest.mark.parametrize(
    ("webhook_url", "expected_key"),
    [
        ("https://discord.com/api/webhooks/123456/token_dummy", "embeds"),
        ("https://hooks.slack.com/services/T000/B000/XXXX", "text"),
        ("https://ntfy.sh/example-topic", None),
        ("https://example.com/webhook/custom", "event"),
    ],
)
def test_send_webhook_notification_supports_four_providers(
    webhook_url: str,
    expected_key: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """upload_youtube.send_webhook_notification が Discord / Slack / ntfy.sh / 汎用 JSON へ適切な形式で送信できること。"""
    captured: dict = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return MagicMock(status_code=204, text="")

    monkeypatch.setattr(uy.requests, "post", fake_post)

    ok = uy.send_webhook_notification(
        webhook_url,
        channel_title="サンプルチャンネル",
        video_title="テスト動画 #Shorts",
        video_id="VID_SAMPLE1",
        privacy="private",
    )
    assert ok is True
    assert captured["url"] == webhook_url

    if expected_key is None:
        # ntfy.sh は UTF-8 ボディと Title/Click ヘッダで送信されること
        assert "data" in captured["kwargs"]
        assert "https://studio.youtube.com/video/VID_SAMPLE1/edit" in captured["kwargs"]["data"].decode("utf-8")
        assert captured["kwargs"]["headers"]["Title"] == "YouTube Upload Complete"
    else:
        payload = captured["kwargs"]["json"]
        assert expected_key in payload
