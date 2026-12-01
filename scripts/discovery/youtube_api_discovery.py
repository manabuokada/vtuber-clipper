"""YouTube Data API v3 を用いた Stage 1 軽量候補探索モジュール。

channels.list（最大 50 件一括）→ playlistItems.list → videos.list（最大 50 件一括）により、
配信前の待機所や配信中枠を含めてエラーなく高速にチャンネル・動画メタデータを取得する。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
import os
from pathlib import Path
import re
from typing import Any

from scripts.common.settings import matches_subscriber_bounds

ISO8601_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def parse_iso8601_duration(duration: str | None) -> int | None:
    """ISO 8601 形式の再生時間（例: PT1H2M3S）を秒数へ変換する。不正時は None。"""
    if not duration:
        return None
    m = ISO8601_DURATION_RE.match(str(duration).strip())
    if not m:
        return None
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _safe_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _chunked(items: list[str], size: int = 50) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def build_youtube_readonly_client(
    *,
    api_key: str | None = None,
    token_path: Path | None = None,
) -> Any | None:
    """YouTube Data API v3 の読み取りクライアントを構築する（API キー優先、次に OAuth token.json）。"""
    try:
        from googleapiclient.discovery import build
    except ImportError:
        return None

    resolved_key = (api_key or os.environ.get("YOUTUBE_API_KEY") or "").strip()
    if resolved_key:
        return build("youtube", "v3", developerKey=resolved_key, cache_discovery=False)

    if token_path and token_path.exists():
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_file(str(token_path))
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
            if creds.valid:
                return build("youtube", "v3", credentials=creds, cache_discovery=False)
        except Exception:
            return None

    return None


def fetch_channels_metadata(yt_client: Any, channel_ids: list[str]) -> list[dict[str, Any]]:
    """channels.list を最大 50 件バッチで呼び出し、チャンネル詳細一覧を返す。"""
    results: list[dict[str, Any]] = []
    for batch in _chunked(channel_ids, 50):
        resp = (
            yt_client.channels()
            .list(
                part="snippet,statistics,contentDetails",
                id=",".join(batch),
                maxResults=50,
            )
            .execute()
        )
        results.extend(resp.get("items") or [])
    return results


def fetch_latest_videos_for_channels(
    yt_client: Any,
    channel_items: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """各チャンネルの uploads プレイリストから最新動画を取得し、(channel_id -> video_item, 取得失敗 channel_id 集合) を返す。"""
    ch_to_vid: dict[str, str] = {}
    vid_to_ch: dict[str, str] = {}
    vid_ids: list[str] = []
    failed_cids: set[str] = set()

    for ch in channel_items:
        cid = ch.get("id")
        uploads_pl = (ch.get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads")
        if not cid or not uploads_pl:
            continue
        try:
            pl_resp = (
                yt_client.playlistItems()
                .list(
                    part="contentDetails",
                    playlistId=uploads_pl,
                    maxResults=1,
                )
                .execute()
            )
            pl_items = pl_resp.get("items") or []
            if pl_items:
                vid = (pl_items[0].get("contentDetails") or {}).get("videoId")
                if vid:
                    ch_to_vid[cid] = vid
                    vid_to_ch[vid] = cid
                    vid_ids.append(vid)
        except Exception:
            failed_cids.add(cid)
            continue

    vid_map: dict[str, dict[str, Any]] = {}
    for batch in _chunked(vid_ids, 50):
        try:
            v_resp = (
                yt_client.videos()
                .list(
                    part="snippet,contentDetails,statistics,liveStreamingDetails",
                    id=",".join(batch),
                    maxResults=50,
                )
                .execute()
            )
            for v in v_resp.get("items") or []:
                if v.get("id"):
                    vid_map[v["id"]] = v
        except Exception:
            for vid in batch:
                if vid in vid_to_ch:
                    failed_cids.add(vid_to_ch[vid])
            continue

    return {cid: vid_map[vid] for cid, vid in ch_to_vid.items() if vid in vid_map}, failed_cids


def inspect_channels_via_api(
    yt_client: Any,
    channel_ids: list[str],
    *,
    known_ids: set[str],
    exclude_pattern: re.Pattern[str],
    evaluate_guidelines_fn: Callable[..., dict[str, Any] | None],
    max_subscribers: int,
    min_subscribers: int = 0,
    allow_unknown_subscribers: bool = False,
    require_strong_welcome: bool = False,
    fetch_external_guideline: bool = False,
    extract_external_urls_fn: Callable[[str], list[str]] | None = None,
    fetch_url_text_fn: Callable[..., tuple[str | None, str | None]] | None = None,
    max_video_count: int | None = None,
    min_date: str = "",
    discovery_source: str = "vtuberdiscovery",
    today: date | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """チャンネル ID 群を YouTube Data API v3 で一括評価し、(新規候補一覧, 統計辞書) を返す。"""
    ref_today = (today or date.today()).isoformat()
    target_ids = [cid for cid in channel_ids if cid and cid not in known_ids]
    stats_summary = {
        "input_channels": len(channel_ids),
        "unchecked_channels": len(target_ids),
        "fetched_channels": 0,
        "passed_prefilter": 0,
        "matched": 0,
    }
    if not target_ids:
        return [], stats_summary

    ch_items = fetch_channels_metadata(yt_client, target_ids)
    stats_summary["fetched_channels"] = len(ch_items)

    prefiltered: list[dict[str, Any]] = []
    for ch in ch_items:
        cid = ch.get("id")
        if not cid or cid in known_ids:
            continue
        sn = ch.get("snippet") or {}
        st = ch.get("statistics") or {}
        ch_name = str(sn.get("title") or "")
        if exclude_pattern.search(ch_name):
            known_ids.add(cid)
            continue

        subs = None if st.get("hiddenSubscriberCount") else _safe_int(st.get("subscriberCount"))
        if not matches_subscriber_bounds(
            subs,
            max_subscribers=max_subscribers,
            min_subscribers=min_subscribers,
            allow_unknown_subscribers=allow_unknown_subscribers,
        ):
            known_ids.add(cid)
            continue

        video_count = _safe_int(st.get("videoCount"))
        if max_video_count is not None and video_count is not None and video_count > max_video_count:
            # --source all 時に後続の検索経路へ上限超過チャンネルが再流入しないよう実行中セットへ記録
            known_ids.add(cid)
            continue

        prefiltered.append(ch)

    stats_summary["passed_prefilter"] = len(prefiltered)
    latest_videos, failed_video_cids = fetch_latest_videos_for_channels(yt_client, prefiltered)

    new_candidates: list[dict[str, Any]] = []
    for ch in prefiltered:
        cid = ch["id"]
        if cid in failed_video_cids:
            # 一時的な API 取得失敗時は不完全な候補を保存せず、次回再取得対象に残す
            continue
        sn = ch.get("snippet") or {}
        st = ch.get("statistics") or {}
        ch_name = str(sn.get("title") or "")
        handle = sn.get("customUrl")
        about_desc = str(sn.get("description") or "")
        subs = None if st.get("hiddenSubscriberCount") else _safe_int(st.get("subscriberCount"))
        video_count = _safe_int(st.get("videoCount"))
        published_at = str(sn.get("publishedAt") or "")[:10]
        channel_url = f"https://www.youtube.com/channel/{cid}"

        v = latest_videos.get(cid) or {}
        vsn = v.get("snippet") or {}
        vcd = v.get("contentDetails") or {}
        vst = v.get("statistics") or {}
        vid = v.get("id")
        vtitle = str(vsn.get("title") or "")
        vdesc = str(vsn.get("description") or "")
        vdate = str(vsn.get("publishedAt") or "")[:10].replace("-", "")
        live_state = str(vsn.get("liveBroadcastContent") or "none")
        vurl = f"https://www.youtube.com/watch?v={vid}" if vid else channel_url

        if exclude_pattern.search(f"{ch_name} {vtitle}"):
            continue
        if min_date and vdate and vdate < min_date:
            continue

        external_texts: list[tuple[str, str]] = []
        if fetch_external_guideline and extract_external_urls_fn and fetch_url_text_fn:
            ext_candidates = extract_external_urls_fn(f"{vdesc}\n{about_desc}")
            for ext_u in ext_candidates[:2]:
                ext_txt, _ext_hash_or_err = fetch_url_text_fn(ext_u, timeout=8)
                if ext_txt:
                    external_texts.append((ext_u, ext_txt))

        eval_res = evaluate_guidelines_fn(
            video_description=vdesc,
            about_description=about_desc,
            external_texts=external_texts,
            require_strong_welcome=require_strong_welcome,
        )
        if not eval_res:
            continue

        cand = {
            "id": cid,
            "name": ch_name,
            "handle": handle,
            "channel_url": channel_url,
            "x_url": eval_res["x_url"],
            "subscribers": subs,
            "video_count": video_count,
            "channel_published_at": published_at or None,
            "discovery_source": discovery_source,
            "status": "pending_review",
            "discovered_at": ref_today,
            "explicit_clip_ok": eval_res["explicit_clip_ok"],
            "strong_welcome": eval_res["strong_welcome"],
            "clip_tag": eval_res["clip_tag"],
            "guideline_source": vurl,
            "guideline_locations": eval_res["guideline_locations"],
            "guideline_excerpt": eval_res["guideline_excerpt"],
            "external_guideline_urls": eval_res["external_guideline_urls"],
            "sample_video": {
                "id": vid,
                "title": vtitle,
                "url": vurl if vid else None,
                "upload_date": vdate or None,
                "duration_sec": parse_iso8601_duration(vcd.get("duration")),
                "view_count": _safe_int(vst.get("viewCount")),
                "live_broadcast_content": live_state,
            },
            # Stage 1（API のみ）では未精査として None を記録し、Stage 2（enrich_candidates.py）で補完する
            "has_ja_subs": None,
            "has_live_chat": None,
        }
        new_candidates.append(cand)
        known_ids.add(cid)

    stats_summary["matched"] = len(new_candidates)
    return new_candidates, stats_summary
