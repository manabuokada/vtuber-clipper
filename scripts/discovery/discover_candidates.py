#!/usr/bin/env python3
"""
切り抜き許可（切り抜きOK／切り抜き歓迎／切り抜きタグ等）を明記している
新人・個人勢VTuber候補を自動探索し、config/candidates.yaml に追記するスクリプト。

※ここでは候補登録のみ行い、自動切り抜きは絶対に実行しません。
  承認は scripts/discovery/manage_channels.py approve <handle> で人間が行います。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import quote_plus, urlparse
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.runtime import resolve_ytdlp_executable  # noqa: E402
from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    LEGACY_UPLOAD_CONFIG_PATH,
    load_settings,
    matches_subscriber_bounds,
    resolve_data_paths,
    resolve_discovery_config,
    resolve_notification_urls,
)
from scripts.discovery.capture_evidence import fetch_url_text  # noqa: E402
from scripts.discovery.external_sources import fetch_external_source_channel_ids  # noqa: E402
from scripts.discovery.youtube_api_discovery import (  # noqa: E402
    build_youtube_readonly_client,
    inspect_channels_via_api,
)
from scripts.publish.notify_alert import send_alert  # noqa: E402

CHANNELS_PATH = BASE_DIR / "config" / "channels.yaml"
CANDIDATES_PATH = BASE_DIR / "config" / "candidates.yaml"
TOKEN_PATH = BASE_DIR / "config" / "token.json"

# YouTube 検索 URL のアップロード日順ソートパラメータ（yt-dlp は ytsearchdate 非対応のため URL 経由で指定）
YOUTUBE_DATE_SORT_SP = "CAI%3D"

X_URL_PATTERN = re.compile(r"https?://(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,30})")
URL_EXTRACT_PATTERN = re.compile(r"https?://[^\s　<>()（）「」『』【】\[\]]+", re.IGNORECASE)
EXTERNAL_GUIDELINE_DOMAINS = (
    "lit.link",
    "profcard.info",
    "potofu.me",
    "linktr.ee",
    "notion.site",
    "note.com",
    "fanbox.cc",
    "fori.io",
    "carrd.co",
    "sites.google.com",
    "profu.link",
)
SKIP_EXTERNAL_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "x.com",
    "twitter.com",
    "marshmallow-qa.com",
    "instagram.com",
    "tiktok.com",
    "twitch.tv",
    "discord.gg",
    "discord.com",
)
GUIDELINE_CONTEXT_RE = re.compile(r"ガイドライン|規約|利用|二次創作|切り抜き|ルール|プロフィール|リンク", re.IGNORECASE)
STRONG_WELCOME_PATTERN = re.compile(
    r"切り抜き.*(大歓迎|歓迎|OK|ＯＫ|自由|可能|許可|嬉しい|ぜひ|是非)|"
    r"(大歓迎|歓迎|OK|ＯＫ|自由).*切り抜き",
    re.IGNORECASE,
)

EXCLUDE_PATTERN = re.compile(
    r"切り抜き(チャンネル|部屋|まとめ|専門|ch|Ch|CH)|切抜|【[^】]*切り抜き[^】]*】|解説アニメ|"
    r"ホロライブ|にじさんじ|ぶいすぽ|あおぎり高校|ななしいんく|のりプロ|VShojo|Vspo",
    re.IGNORECASE,
)

CLIP_LINE_PATTERN = re.compile(r"切り抜き|二次創作|ガイドライン")
POSITIVE_PERMISSION_PATTERN = re.compile(
    r"切り抜き.*(OK|ＯＫ|歓迎|自由|可能|大歓迎|タグ|どうぞ|嬉しい|募集中|許可)|"
    r"(OK|ＯＫ|歓迎|自由|大歓迎|募集中).*切り抜き|"
    r"切り抜きタグ|切り抜き(用)?ハッシュタグ",
    re.IGNORECASE,
)
NEGATIVE_PERMISSION_PATTERN = re.compile(r"切り抜き.*(禁止|NG|ＮＧ|不可|ご遠慮)")
HASHTAG_PATTERN = re.compile(r"[#＃][^\s　/／,、]+")


def build_keyword_specs(mode: str, *, today: date | None = None) -> list[tuple[str, int]]:
    """探索モードと現在日付から (検索キーワード, 取得件数上限) の一覧を動的に生成する。"""
    ref = today or date.today()
    prev_year, prev_month = (ref.year - 1, 12) if ref.month == 1 else (ref.year, ref.month - 1)
    cur_ym = f"{ref.year}年{ref.month}月"
    prev_ym = f"{prev_year}年{prev_month}月"
    year_str = str(ref.year)

    if mode == "newcomer":
        return [
            (f"初配信 新人VTuber 個人勢 {cur_ym}", 20),
            (f"初配信 新人VTuber 個人勢 {prev_ym}", 20),
            ("初配信 デビュー 新人VTuber 個人勢 切り抜き", 20),
            ("新人VTuber デビュー 雑談 切り抜きタグ", 20),
        ]
    if mode == "micro_debut":
        return [
            ("初配信 新人vtuber 切り抜き大歓迎", 20),
            ("初配信 個人勢vtuber 切り抜き歓迎", 20),
            (f"初配信 新人vtuber 切り抜きOK {year_str}", 20),
            ("新人vtuber 雑談 切り抜きも大歓迎", 20),
            (f"個人勢vtuber デビュー 切り抜き大歓迎 {year_str}", 20),
        ]
    return [
        ("個人勢VTuber 初配信 切り抜き", 15),
        ("新人VTuber 個人勢 雑談 切り抜き", 15),
        ("個人勢VTuber 切り抜き歓迎", 15),
        ("新人VTuber 切り抜きOK 雑談", 15),
    ]


def build_date_sorted_search_url(keyword: str) -> str:
    """YouTube のアップロード日順検索 URL（sp=CAI%3D）を生成する。"""
    return f"https://www.youtube.com/results?search_query={quote_plus(keyword)}&sp={YOUTUBE_DATE_SORT_SP}"


def build_search_specs(
    mode: str,
    *,
    search_sort: str = "both",
    today: date | None = None,
) -> list[dict[str, Any]]:
    """モード・検索順（relevance / date / both）に応じた yt-dlp 検索仕様一覧を生成する。"""
    sort_mode = search_sort if search_sort in {"relevance", "date", "both"} else "both"
    specs: list[dict[str, Any]] = []
    for keyword, limit in build_keyword_specs(mode, today=today):
        if sort_mode in {"relevance", "both"}:
            specs.append(
                {
                    "sort": "relevance",
                    "keyword": keyword,
                    "label": f"[関連度] {keyword}",
                    "target": f"ytsearch{limit}:{keyword}",
                    "playlist_end": None,
                }
            )
        if sort_mode in {"date", "both"}:
            specs.append(
                {
                    "sort": "date",
                    "keyword": keyword,
                    "label": f"[新着順] {keyword}",
                    "target": build_date_sorted_search_url(keyword),
                    "playlist_end": limit,
                }
            )
    return specs


def interleave_search_results(result_lists: list[list[dict]]) -> list[dict]:
    """複数検索（関連度順・新着順等）の結果をラウンドロビンで交互結合し偏りを防ぐ。"""
    merged: list[dict] = []
    max_len = max((len(lst) for lst in result_lists), default=0)
    for idx in range(max_len):
        for lst in result_lists:
            if idx < len(lst):
                merged.append(lst[idx])
    return merged


def load_yaml(path: Path, key: str) -> dict:
    if not path.exists():
        return {"version": 1, key: []}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.setdefault("version", 1)
    data.setdefault(key, [])
    return data


def save_yaml(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8",
    )


def flat_search(
    query: str,
    *,
    playlist_end: int | None = None,
    timeout: int = 45,
) -> tuple[list[dict], str | None]:
    """yt-dlp でフラット検索を実行し、(結果一覧, エラー理由または None) を返す。"""
    cmd = [resolve_ytdlp_executable(), "--flat-playlist", "--dump-json", "--no-warnings"]
    if playlist_end is not None and playlist_end > 0:
        cmd += ["--playlist-end", str(playlist_end)]
    cmd.append(query)

    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return [], f"timeout ({timeout}s)"
    except OSError as e:
        return [], f"os_error: {e}"

    if p.returncode != 0:
        detail = (p.stderr or p.stdout or f"exit {p.returncode}").strip().splitlines()
        msg = detail[-1][:180] if detail else f"exit {p.returncode}"
        return [], f"yt-dlp error (exit {p.returncode}): {msg}"

    items = []
    for line in p.stdout.splitlines():
        if not line.strip():
            continue
        try:
            items.append(json.loads(line))
        except Exception:
            pass
    return items, None


def build_channel_about_url(channel_url: str) -> str:
    """チャンネル URL から概要欄ページ（/about）URL を安全に組み立てる。"""
    raw = str(channel_url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        _ = parsed.port
    except ValueError:
        return ""
    if not parsed.scheme or not parsed.netloc:
        return ""
    path = re.sub(
        r"/(?:videos|streams|shorts|featured|live|playlists|community|about)/?$",
        "",
        parsed.path.rstrip("/"),
        flags=re.IGNORECASE,
    )
    return f"{parsed.scheme}://{parsed.netloc}{path}/about"


def fetch_channel_about_description(channel_url: str, *, timeout: int = 25) -> str:
    """チャンネル概要欄（/about）のテキストを yt-dlp 経由で取得する（失敗時は空文字）。"""
    about_url = build_channel_about_url(channel_url)
    if not about_url:
        return ""
    try:
        p = subprocess.run(
            [
                resolve_ytdlp_executable(),
                "--playlist-items",
                "0",
                "--dump-single-json",
                "--no-warnings",
                about_url,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if p.returncode != 0 or not p.stdout.strip():
        return ""
    try:
        meta = json.loads(p.stdout)
        return str(meta.get("description") or "")
    except Exception:
        return ""


def _host_matches_any(host: str, domains: tuple[str, ...]) -> bool:
    clean = host.strip().lower().rstrip(".")
    return any(clean == dom or clean.endswith(f".{dom}") for dom in domains)


def extract_external_guideline_urls(text: str) -> list[str]:
    """動画概要欄やチャンネル概要欄から外部ガイドライン・プロフィール候補 URL を重複排除して抽出する。"""
    lines = str(text or "").splitlines()
    found: list[str] = []
    for i, line in enumerate(lines):
        raw_urls = URL_EXTRACT_PATTERN.findall(line)
        if not raw_urls:
            continue
        context = " ".join(lines[max(0, i - 1) : min(len(lines), i + 2)])
        for raw_u in raw_urls:
            u = raw_u.rstrip(".,;:!?、。)]}）」』】>")
            try:
                parsed = urlparse(u)
                _ = parsed.port
            except ValueError:
                continue
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                continue
            host = parsed.hostname.lower()
            if _host_matches_any(host, SKIP_EXTERNAL_DOMAINS):
                continue
            is_known_domain = _host_matches_any(host, EXTERNAL_GUIDELINE_DOMAINS)
            if is_known_domain or GUIDELINE_CONTEXT_RE.search(context) or GUIDELINE_CONTEXT_RE.search(u):
                if u not in found:
                    found.append(u)
    return found


def evaluate_candidate_guidelines(
    *,
    video_description: str,
    about_description: str = "",
    external_texts: list[tuple[str, str]] | None = None,
    require_strong_welcome: bool = False,
) -> dict[str, Any] | None:
    """動画概要欄・チャンネル概要欄・外部ガイドライン本文を統合して切り抜き可否と抽出情報を判定する。

    禁止語句が含まれる場合、または切り抜き関連言及が 1 件も見つからない場合は None を返す。
    """
    sources: list[tuple[str, str]] = [("video_description", video_description or "")]
    if about_description:
        sources.append(("channel_about", about_description))
    for _ext_url, ext_text in external_texts or []:
        if ext_text:
            sources.append(("external_guideline", ext_text))

    clip_lines: list[str] = []
    seen_lines: set[str] = set()
    guideline_locations: list[str] = []

    for loc, text in sources:
        matched_in_source = False
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if NEGATIVE_PERMISSION_PATTERN.search(line):
                return None
            if CLIP_LINE_PATTERN.search(line):
                matched_in_source = True
                if line not in seen_lines:
                    seen_lines.add(line)
                    clip_lines.append(line)
        if matched_in_source and loc not in guideline_locations:
            guideline_locations.append(loc)

    if not clip_lines:
        return None

    joined = "\n".join(clip_lines)
    if NEGATIVE_PERMISSION_PATTERN.search(joined):
        return None

    explicit_ok = bool(POSITIVE_PERMISSION_PATTERN.search(joined))
    strong_welcome = bool(STRONG_WELCOME_PATTERN.search(joined))
    if require_strong_welcome and not strong_welcome:
        return None

    combined_profile_text = "\n".join(t for t in (video_description, about_description) if t)
    external_urls = extract_external_guideline_urls(combined_profile_text)
    x_urls = extract_x_handles(combined_profile_text)

    return {
        "explicit_clip_ok": explicit_ok,
        "strong_welcome": strong_welcome,
        "clip_tag": extract_clip_tag(clip_lines),
        "guideline_excerpt": clip_lines[:5],
        "guideline_locations": guideline_locations,
        "external_guideline_urls": external_urls,
        "x_url": x_urls[0] if x_urls else None,
    }


def notify_new_candidates(
    candidates: list[dict[str, Any]],
    *,
    notify_url: str | None,
    no_notify: bool = False,
) -> bool:
    """新規候補が見つかった場合に Webhook へ概要一覧を通知する。"""
    if not candidates or no_notify or not notify_url:
        return False
    lines = [f"新規 VTuber 候補を {len(candidates)} 件発見しました（自動承認なし・要人間確認）。"]
    for c in candidates[:8]:
        ok_mark = "★明示OK" if c.get("explicit_clip_ok") else "言及あり"
        subs = c.get("subscribers")
        vc = c.get("video_count")
        pub = c.get("channel_published_at") or "不明"
        tag = c.get("clip_tag") or "-"
        lines.append(
            f"- [{ok_mark}] {c.get('name')} ({c.get('handle') or c.get('id')}) | "
            f"登録者:{subs} / 動画:{vc} / 開設:{pub} / タグ:{tag}\n  {c.get('channel_url')}"
        )
    if len(candidates) > 8:
        lines.append(f"...他 {len(candidates) - 8} 件（candidates.yaml を参照）")
    return send_alert(
        notify_url,
        title=f"新規 VTuber 候補を {len(candidates)} 件発見",
        message="\n".join(lines),
        severity="info",
        action_hint="ローカルで Stage 2 精査・競合チェック・証跡保全を行い、問題なければ承認してください。",
        source="discover_candidates.py",
    )


def notify_search_failures(
    failures: list[tuple[str, str]],
    *,
    total_queries: int,
    alert_url: str | None,
    no_notify: bool = False,
) -> bool:
    """候補探索でタイムアウト・検索失敗が発生した場合に 1 通の集約アラートを送信する。"""
    if not failures or no_notify or not alert_url:
        return False
    severity = "error" if len(failures) >= total_queries and total_queries > 0 else "warning"
    lines = [f"候補探索クエリ {total_queries} 件中 {len(failures)} 件でタイムアウト／検索エラーが発生しました。"]
    for q, err in failures[:10]:
        lines.append(f"- {q[:80]}: {err[:140]}")
    if len(failures) > 10:
        lines.append(f"...他 {len(failures) - 10} 件")
    return send_alert(
        alert_url,
        title="候補探索でタイムアウト／検索エラー発生",
        message="\n".join(lines),
        severity=severity,
        action_hint="ネットワーク状況および yt-dlp バージョンを確認してください。",
        source="discover_candidates.py",
    )


def inspect_video(video_id: str) -> dict | None:
    url = f"https://www.youtube.com/watch?v={video_id}"
    p = subprocess.run(
        [resolve_ytdlp_executable(), "--dump-single-json", "--skip-download", "--no-warnings", "--no-playlist", url],
        capture_output=True,
        text=True,
        timeout=35,
    )
    if p.returncode != 0 or not p.stdout.strip():
        return None
    try:
        return json.loads(p.stdout)
    except Exception:
        return None


def extract_clip_tag(lines: list[str]) -> str | None:
    for line in lines:
        tags = HASHTAG_PATTERN.findall(line)
        for t in tags:
            return t.replace("＃", "#")
    return None


def extract_x_handles(desc: str) -> list[str]:
    handles = []
    for m in X_URL_PATTERN.finditer(desc):
        h = m.group(1)
        if h.lower() in {"intent", "share", "hashtag", "search", "home"}:
            continue
        url = f"https://x.com/{h}"
        if url not in handles:
            handles.append(url)
    return handles


def build_exclude_pattern(extra_keywords: list[str] | None = None) -> re.Pattern[str]:
    """既定の除外正規表現に、設定ファイルで追加された除外キーワードを結合する。"""
    cleaned = [k.strip() for k in (extra_keywords or []) if k and k.strip()]
    if not cleaned:
        return EXCLUDE_PATTERN
    extra_expr = "|".join(re.escape(k) for k in cleaned)
    return re.compile(f"(?:{EXCLUDE_PATTERN.pattern})|(?:{extra_expr})", re.IGNORECASE)


def main():
    parser = argparse.ArgumentParser(description="切り抜き許可済み新人・個人勢VTuber候補を探索")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument("--mode", choices=["default", "newcomer", "micro_debut"], default=None, help="探索モード")
    parser.add_argument(
        "--source",
        choices=["youtube", "vtuberdiscovery", "all"],
        default=None,
        help="探索ソース（youtube: YouTube検索 / vtuberdiscovery: 外部新人ディレクトリ＋API v3 / all: 両方）",
    )
    parser.add_argument(
        "--search-sort",
        choices=["relevance", "date", "both"],
        default=None,
        help="検索ソート順（relevance: 関連度順 / date: 新着順 sp=CAI%%3D / both: 併用）",
    )
    parser.add_argument(
        "--check-channel-about",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="登録者数フィルタ通過候補のチャンネル概要欄（/about）も確認するか",
    )
    parser.add_argument(
        "--fetch-external-guideline",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="抽出した外部ガイドラインURLの本文も軽量取得して補助判定するか",
    )
    parser.add_argument("--max-inspect", type=int, default=None, help="詳細確認する最大動画数")
    parser.add_argument("--workers", type=int, default=None, help="並列数")
    parser.add_argument("--max-subs", type=int, default=None, help="登録者数上限（新人・個人勢向け）")
    parser.add_argument("--min-subs", type=int, default=None, help="登録者数下限")
    parser.add_argument("--max-video-count", type=int, default=None, help="総動画数上限（新人絞り込み用）")
    parser.add_argument(
        "--allow-unknown-subs",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="登録者数が非公開/不明（null）のチャンネルを許可するか",
    )
    parser.add_argument("--min-date", default=None, help="アップロード日下限 YYYYMMDD")
    parser.add_argument(
        "--require-strong-welcome",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="『切り抜き大歓迎/OK』等の明示文言を必須にする",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="共有データハブのディレクトリ（配下の channels.yaml / candidates.yaml を使用）",
    )
    parser.add_argument("--channels-path", type=Path, default=None, help="channels.yaml の明示パス")
    parser.add_argument("--candidates-path", type=Path, default=None, help="candidates.yaml の明示パス")
    parser.add_argument("--api-key", default=None, help="YouTube Data API v3 キー（未指定時は YOUTUBE_API_KEY / token.json）")
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Public CI 向け：標準出力に配信者名・URL等の固有名詞を出さず件数・ステータスのみ出力",
    )
    parser.add_argument("--notify", action="store_true", help="新規候補発見時に Webhook 通知を送信する")
    parser.add_argument("--notify-url", default=None, help="新規候補通知先 Webhook URL（未指定時は settings.yaml / 環境変数から解決）")
    parser.add_argument("--alert-url", default=None, help="異常通知先 Webhook URL（未指定時は settings.yaml から解決）")
    parser.add_argument("--no-notify", action="store_true", help="タイムアウト・エラー時および新規候補通知をすべてスキップ")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    cfg = resolve_discovery_config(
        settings,
        mode=args.mode,
        source=args.source,
        search_sort=args.search_sort,
        check_channel_about=args.check_channel_about,
        fetch_external_guideline=args.fetch_external_guideline,
        max_inspect=args.max_inspect,
        workers=args.workers,
        max_subscribers=args.max_subs,
        min_subscribers=args.min_subs,
        max_video_count=args.max_video_count,
        allow_unknown_subscribers=args.allow_unknown_subs,
        min_date=args.min_date,
        require_strong_welcome=args.require_strong_welcome,
    )
    notif_urls = resolve_notification_urls(
        settings,
        legacy_upload_config_path=LEGACY_UPLOAD_CONFIG_PATH,
        cli_notify_url=args.notify_url,
        cli_alert_url=args.alert_url,
    )
    notify_url = notif_urls["notify_webhook_url"]
    alert_url = notif_urls["alert_webhook_url"]
    exclude_pattern = build_exclude_pattern(cfg["extra_exclude_keywords"])

    resolved_paths = resolve_data_paths(
        settings,
        data_dir=args.data_dir,
        channels_path=args.channels_path,
        candidates_path=args.candidates_path,
        default_channels_path=CHANNELS_PATH,
        default_candidates_path=CANDIDATES_PATH,
        warn_on_fallback=not args.quiet,
    )
    channels_path = resolved_paths["channels_path"]
    candidates_path = resolved_paths["candidates_path"]

    ch_data = load_yaml(channels_path, "channels")
    cand_data = load_yaml(candidates_path, "candidates")
    known_ids = {c["id"] for c in ch_data["channels"]} | {c["id"] for c in cand_data["candidates"]}

    new_candidates: list[dict[str, Any]] = []
    source_mode = cfg["source"]
    fallback_to_youtube = False

    # Stage 1: 外部新人ディレクトリ ＋ YouTube Data API v3
    if source_mode in {"vtuberdiscovery", "all"}:
        if not args.quiet:
            print(
                f"[Stage 1] 外部新人ディレクトリ（vtuberdiscovery）＋ YouTube Data API v3 で探索中 "
                f"(登録者:{cfg['min_subscribers']}〜{cfg['max_subscribers']}, 動画数上限:{cfg['max_video_count']})..."
            )
        ext_ids, ext_failures = fetch_external_source_channel_ids(["vtuberdiscovery"])
        if ext_failures:
            notify_search_failures(
                ext_failures,
                total_queries=1,
                alert_url=alert_url,
                no_notify=args.no_notify,
            )
            if not args.quiet:
                for src_name, err in ext_failures:
                    print(f"[警告] 外部ソース取得失敗 ({src_name}): {err}", file=sys.stderr)

        if ext_ids:
            yt_client = build_youtube_readonly_client(api_key=args.api_key, token_path=TOKEN_PATH)
            if yt_client is None:
                fallback_to_youtube = True
                print(
                    "[警告] YouTube Data API v3 クライアントを初期化できなかったため、既存の YouTube 検索（yt-dlp）へフォールバックします。",
                    file=sys.stderr,
                )
            else:
                api_candidates, api_stats = inspect_channels_via_api(
                    yt_client,
                    ext_ids,
                    known_ids=known_ids,
                    exclude_pattern=exclude_pattern,
                    evaluate_guidelines_fn=evaluate_candidate_guidelines,
                    max_subscribers=cfg["max_subscribers"],
                    min_subscribers=cfg["min_subscribers"],
                    allow_unknown_subscribers=cfg["allow_unknown_subscribers"],
                    require_strong_welcome=cfg["require_strong_welcome"],
                    fetch_external_guideline=cfg["fetch_external_guideline"],
                    extract_external_urls_fn=extract_external_guideline_urls,
                    fetch_url_text_fn=fetch_url_text,
                    max_video_count=cfg["max_video_count"],
                    min_date=cfg["min_date"],
                    discovery_source="vtuberdiscovery",
                )
                new_candidates.extend(api_candidates)
                if args.quiet:
                    print(
                        f"stage1_api: input={api_stats['input_channels']} "
                        f"fetched={api_stats['fetched_channels']} "
                        f"prefiltered={api_stats['passed_prefilter']} "
                        f"matched={api_stats['matched']}"
                    )

    # 既存フロー: YouTube 検索 ＋ yt-dlp（API 未認証時のフォールバック含む）
    if source_mode in {"youtube", "all"} or fallback_to_youtube:
        search_specs = build_search_specs(cfg["mode"], search_sort=cfg["search_sort"])
        if not args.quiet:
            print(
                f"1) YouTube 検索（mode={cfg['mode']}, sort={cfg['search_sort']}, /about確認:{cfg['check_channel_about']}, "
                f"登録者:{cfg['min_subscribers']}〜{cfg['max_subscribers']}, "
                f"非公開許可:{cfg['allow_unknown_subscribers']}, 歓迎必須:{cfg['require_strong_welcome']}）..."
            )
        search_results_by_idx: list[list[dict]] = [[] for _ in search_specs]
        search_failures: list[tuple[str, str]] = []
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(search_specs)))) as ex:
            fut_to_spec = {
                ex.submit(flat_search, spec["target"], playlist_end=spec["playlist_end"]): (idx, spec)
                for idx, spec in enumerate(search_specs)
            }
            for f in as_completed(fut_to_spec):
                idx, spec = fut_to_spec[f]
                items, err = f.result()
                if err:
                    search_failures.append((spec["label"], err))
                    if not args.quiet:
                        print(f"[警告] 検索失敗 ({spec['label']}): {err}", file=sys.stderr)
                search_results_by_idx[idx] = items

        raw_entries = interleave_search_results(search_results_by_idx)

        if search_failures:
            notify_search_failures(
                search_failures,
                total_queries=len(search_specs),
                alert_url=alert_url,
                no_notify=args.no_notify,
            )

        # Deduplicate by channel_id (or uploader) and pre-filter
        to_inspect = []
        seen_ch = set(known_ids)
        for e in raw_entries:
            vid = e.get("id")
            cid = e.get("channel_id") or e.get("uploader_id") or vid
            title = e.get("title") or ""
            ch_name = e.get("channel") or e.get("uploader") or ""
            dur = e.get("duration") or 0
            if not vid or cid in seen_ch:
                continue
            if exclude_pattern.search(f"{ch_name} {title}"):
                continue
            # Prefer actual streams / talks (>= 3 min) rather than 30s promo shorts
            if dur and dur < 180:
                continue
            seen_ch.add(cid)
            to_inspect.append((vid, ch_name, title))
            if len(to_inspect) >= cfg["max_inspect"]:
                break

        if not args.quiet:
            print(f"2) 候補チャンネル {len(to_inspect)} 件の詳細・概要欄を並列チェック中...")
        with ThreadPoolExecutor(max_workers=cfg["workers"]) as ex:
            fut_map = {ex.submit(inspect_video, vid): (vid, ch, ti) for vid, ch, ti in to_inspect}
            for f in as_completed(fut_map):
                try:
                    d = f.result()
                except Exception:
                    continue
                if not d:
                    continue
                cid = d.get("channel_id")
                if not cid or cid in known_ids:
                    continue
                ch_name = d.get("channel") or d.get("uploader") or ""
                title = d.get("title") or ""
                desc = d.get("description") or ""
                subs = d.get("channel_follower_count")

                if exclude_pattern.search(f"{ch_name} {title}"):
                    continue
                if not matches_subscriber_bounds(
                    subs,
                    max_subscribers=cfg["max_subscribers"],
                    min_subscribers=cfg["min_subscribers"],
                    allow_unknown_subscribers=cfg["allow_unknown_subscribers"],
                ):
                    continue
                if cfg["min_date"] and (d.get("upload_date") or "") < cfg["min_date"]:
                    continue

                about_desc = ""
                if cfg["check_channel_about"] and d.get("channel_url"):
                    about_desc = fetch_channel_about_description(d["channel_url"])

                external_texts: list[tuple[str, str]] = []
                if cfg["fetch_external_guideline"]:
                    ext_candidates = extract_external_guideline_urls(f"{desc}\n{about_desc}")
                    for ext_u in ext_candidates[:2]:
                        ext_txt, _ext_hash_or_err = fetch_url_text(ext_u, timeout=8)
                        if ext_txt:
                            external_texts.append((ext_u, ext_txt))

                eval_res = evaluate_candidate_guidelines(
                    video_description=desc,
                    about_description=about_desc,
                    external_texts=external_texts,
                    require_strong_welcome=cfg["require_strong_welcome"],
                )
                if not eval_res:
                    continue

                has_ja_subs = "ja" in (d.get("subtitles") or {}) or "ja" in (d.get("automatic_captions") or {})
                has_live_chat = "live_chat" in (d.get("subtitles") or {})

                cand = {
                    "id": cid,
                    "name": ch_name,
                    "handle": d.get("uploader_id"),
                    "channel_url": d.get("channel_url"),
                    "x_url": eval_res["x_url"],
                    "subscribers": subs,
                    "discovery_source": "youtube_search",
                    "status": "pending_review",
                    "discovered_at": date.today().isoformat(),
                    "explicit_clip_ok": eval_res["explicit_clip_ok"],
                    "strong_welcome": eval_res["strong_welcome"],
                    "clip_tag": eval_res["clip_tag"],
                    "guideline_source": d.get("webpage_url"),
                    "guideline_locations": eval_res["guideline_locations"],
                    "guideline_excerpt": eval_res["guideline_excerpt"],
                    "external_guideline_urls": eval_res["external_guideline_urls"],
                    "sample_video": {
                        "id": d.get("id"),
                        "title": title,
                        "url": d.get("webpage_url"),
                        "upload_date": d.get("upload_date"),
                        "duration_sec": d.get("duration"),
                        "view_count": d.get("view_count"),
                    },
                    "has_ja_subs": has_ja_subs,
                    "has_live_chat": has_live_chat,
                }
                new_candidates.append(cand)
                known_ids.add(cid)

    new_candidates.sort(
        key=lambda x: (
            bool(x.get("explicit_clip_ok")),
            bool(x.get("has_ja_subs")),
            bool(x.get("has_live_chat")),
            (x.get("sample_video") or {}).get("upload_date") or "",
        ),
        reverse=True,
    )

    cand_data["candidates"].extend(new_candidates)
    save_yaml(candidates_path, cand_data)

    notified = False
    if args.notify and new_candidates:
        notified = notify_new_candidates(
            new_candidates,
            notify_url=notify_url,
            no_notify=args.no_notify,
        )

    if args.quiet:
        print(f"done: new_candidates={len(new_candidates)} notified={str(notified).lower()}")
        return

    print(f"\n完了: 新規候補 {len(new_candidates)} 件を {candidates_path.name} に追加しました。")
    for i, c in enumerate(new_candidates, 1):
        ok_mark = "★明示OK" if c["explicit_clip_ok"] else "言及あり"
        locs = ",".join(c.get("guideline_locations") or [])
        extra = ""
        if c.get("video_count") is not None or c.get("channel_published_at"):
            extra = f" | 動画数:{c.get('video_count')} | 開設:{c.get('channel_published_at')}"
        print(
            f"{i}. [{ok_mark}] {c['name']} ({c['handle']}) | 登録者:{c['subscribers']}{extra} | "
            f"日本語字幕:{c['has_ja_subs']} | チャット:{c['has_live_chat']} | 検出元:{locs}"
        )
        sv = c.get("sample_video") or {}
        print(f"   動画: {(sv.get('title') or '')[:50]} ({sv.get('upload_date')})")
        if c.get("external_guideline_urls"):
            print(f"   外部URL: {', '.join(c['external_guideline_urls'][:2])}")
        for line in c["guideline_excerpt"][:3]:
            print(f"   抜粋: {line[:95]}")


if __name__ == "__main__":
    main()
