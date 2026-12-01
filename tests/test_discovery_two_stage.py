"""Issue #72: 外部新人ディレクトリ＋YouTube Data API v3 の 2 段階探索および Stage 2 精査のユニットテスト。"""

from __future__ import annotations

from datetime import date
from typing import Any

from scripts.common.settings import DEFAULT_SETTINGS, resolve_discovery_config
from scripts.discovery.discover_candidates import (
    build_exclude_pattern,
    evaluate_candidate_guidelines,
)
from scripts.discovery.enrich_candidates import enrich_pending_candidates
from scripts.discovery.external_sources import (
    extract_youtube_channel_ids,
    fetch_external_source_channel_ids,
)
from scripts.discovery.youtube_api_discovery import (
    inspect_channels_via_api,
    parse_iso8601_duration,
)


class _FakeExec:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def execute(self) -> dict[str, Any]:
        return self._payload


class _FakeYouTubeClient:
    """外部通信を行わずに YouTube Data API v3 のレスポンスを模擬するスタブ。"""

    def __init__(
        self,
        channels_items: list[dict[str, Any]],
        playlist_map: dict[str, list[dict[str, Any]]],
        videos_items: list[dict[str, Any]],
    ):
        self._channels_items = channels_items
        self._playlist_map = playlist_map
        self._videos_items = videos_items

    def channels(self):
        items = self._channels_items

        class _Channels:
            def list(self, **kwargs):
                req_ids = set(str(kwargs.get("id", "")).split(","))
                matched = [c for c in items if c["id"] in req_ids]
                return _FakeExec({"items": matched})

        return _Channels()

    def playlistItems(self):
        pl_map = self._playlist_map

        class _PlaylistItems:
            def list(self, **kwargs):
                pid = kwargs.get("playlistId", "")
                return _FakeExec({"items": pl_map.get(pid, [])})

        return _PlaylistItems()

    def videos(self):
        v_items = self._videos_items

        class _Videos:
            def list(self, **kwargs):
                req_ids = set(str(kwargs.get("id", "")).split(","))
                matched = [v for v in v_items if v["id"] in req_ids]
                return _FakeExec({"items": matched})

        return _Videos()


def test_extract_youtube_channel_ids_dedup_and_order():
    """HTML から YouTube チャンネル ID を重複排除・出現順維持で抽出できることを確認する。"""
    html = """
    <a href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa">A</a>
    <a href="https://youtube.com/channel/UCbbbbbbbbbbbbbbbbbbbbbb">B</a>
    <a href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa">A dup</a>
    <a href="https://www.youtube.com/watch?v=12345678901">video</a>
    """
    assert extract_youtube_channel_ids(html) == [
        "UCaaaaaaaaaaaaaaaaaaaaaa",
        "UCbbbbbbbbbbbbbbbbbbbbbb",
    ]


def test_fetch_external_source_channel_ids_handles_unknown_source():
    """未対応の外部ソース名を指定した場合に例外で落ちず失敗リストへ記録されることを確認する。"""
    ids, failures = fetch_external_source_channel_ids(["unknown_source"])
    assert ids == []
    assert len(failures) == 1
    assert failures[0][0] == "unknown_source"


def test_parse_iso8601_duration():
    """ISO 8601 形式の再生時間文字列が正しく秒数へ変換され、不正値は None になることを確認する。"""
    assert parse_iso8601_duration("PT1H2M3S") == 3723
    assert parse_iso8601_duration("PT45M") == 2700
    assert parse_iso8601_duration("P1DT2H") == 93600
    assert parse_iso8601_duration("invalid") is None
    assert parse_iso8601_duration(None) is None


def test_inspect_channels_via_api_filters_and_handles_upcoming():
    """API 探索で登録者数・総動画数上限フィルタが機能し、待機所でも /about から候補抽出できることを確認する。"""
    channels = [
        # 通過対象: 登録者120・動画数10・待機所でも /about に切り抜きタグあり
        {
            "id": "UC1111111111111111111111",
            "snippet": {
                "title": "新人サンプルV",
                "customUrl": "@sample_newcomer",
                "description": "切り抜き大歓迎！ #サンプル切り抜き",
                "publishedAt": "2026-10-01T00:00:00Z",
            },
            "statistics": {"subscriberCount": "120", "videoCount": "10", "hiddenSubscriberCount": False},
            "contentDetails": {"relatedPlaylists": {"uploads": "UU111"}},
        },
        # 除外: 登録者数超過
        {
            "id": "UC2222222222222222222222",
            "snippet": {
                "title": "登録者多いV",
                "customUrl": "@many_subs",
                "description": "切り抜きOK",
                "publishedAt": "2026-10-01T00:00:00Z",
            },
            "statistics": {"subscriberCount": "900", "videoCount": "10", "hiddenSubscriberCount": False},
            "contentDetails": {"relatedPlaylists": {"uploads": "UU222"}},
        },
        # 除外: 総動画数超過（max_video_count=50）
        {
            "id": "UC3333333333333333333333",
            "snippet": {
                "title": "ベテランV",
                "customUrl": "@veteran_v",
                "description": "切り抜きOK",
                "publishedAt": "2023-01-01T00:00:00Z",
            },
            "statistics": {"subscriberCount": "300", "videoCount": "500", "hiddenSubscriberCount": False},
            "contentDetails": {"relatedPlaylists": {"uploads": "UU333"}},
        },
    ]
    playlist_map = {
        "UU111": [{"contentDetails": {"videoId": "vid_upcoming1"}}],
    }
    videos = [
        {
            "id": "vid_upcoming1",
            "snippet": {
                "title": "【初配信】はじめまして！",
                "description": "待機所です！",
                "publishedAt": "2026-11-28T10:00:00Z",
                "liveBroadcastContent": "upcoming",
            },
            "contentDetails": {"duration": "PT0S"},
            "statistics": {"viewCount": "0"},
        }
    ]
    yt = _FakeYouTubeClient(channels, playlist_map, videos)
    known_ids: set[str] = set()
    cands, stats = inspect_channels_via_api(
        yt,
        [c["id"] for c in channels],
        known_ids=known_ids,
        exclude_pattern=build_exclude_pattern([]),
        evaluate_guidelines_fn=evaluate_candidate_guidelines,
        max_subscribers=500,
        min_subscribers=0,
        allow_unknown_subscribers=False,
        max_video_count=50,
        today=date(2026, 12, 1),
    )

    assert stats["fetched_channels"] == 3
    assert stats["passed_prefilter"] == 1
    assert stats["matched"] == 1
    assert len(cands) == 1
    c = cands[0]
    assert c["id"] == "UC1111111111111111111111"
    assert c["video_count"] == 10
    assert c["channel_published_at"] == "2026-10-01"
    assert c["clip_tag"] == "#サンプル切り抜き"
    assert c["sample_video"]["live_broadcast_content"] == "upcoming"
    assert c["has_ja_subs"] is None
    assert c["has_live_chat"] is None


def test_enrich_pending_candidates_updates_only_unenriched():
    """Stage 2 精査が未精査候補のみを更新し、配信中・待機所（is_live）は pending_archive 扱いになることを確認する。"""
    candidates = [
        {
            "id": "UC_a",
            "status": "pending_review",
            "has_ja_subs": None,
            "has_live_chat": None,
            "sample_video": {"id": "vid_ok"},
        },
        {
            "id": "UC_b",
            "status": "pending_review",
            "has_ja_subs": None,
            "has_live_chat": None,
            "sample_video": {"id": "vid_live"},
        },
        {
            "id": "UC_c",
            "status": "pending_review",
            "has_ja_subs": True,
            "has_live_chat": False,
            "sample_video": {"id": "vid_already"},
        },
    ]

    def fake_inspect(vid: str):
        if vid == "vid_ok":
            return {"live_status": "was_live", "subtitles": {"live_chat": [{}]}, "automatic_captions": {"ja": [{}]}}
        if vid == "vid_live":
            return {"live_status": "is_live", "subtitles": {}, "automatic_captions": {}}
        return None

    summary = enrich_pending_candidates(candidates, inspect_fn=fake_inspect)
    assert summary == {"target": 2, "enriched": 1, "skipped_unavailable": 1}
    assert candidates[0]["has_ja_subs"] is True
    assert candidates[0]["has_live_chat"] is True
    assert candidates[0]["enrich_status"] == "ok"
    assert candidates[1]["has_ja_subs"] is None
    assert candidates[1]["enrich_status"] == "pending_archive"
    assert candidates[2]["has_ja_subs"] is True


def test_resolve_discovery_config_source_and_max_video_count():
    """resolve_discovery_config が source および max_video_count の指定値を正しく解決することを確認する。"""
    cfg = resolve_discovery_config(
        DEFAULT_SETTINGS,
        source="vtuberdiscovery",
        max_video_count=100,
    )
    assert cfg["source"] == "vtuberdiscovery"
    assert cfg["max_video_count"] == 100
