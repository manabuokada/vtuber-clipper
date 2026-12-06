#!/usr/bin/env python3
"""
候補VTuberごとに YouTube 上の既存切り抜き本数（第三者 vs 本人）を調査し、
競合度（saturation）を config/candidates.yaml に記録するスクリプト。

デフォルトでは第三者切り抜き 10 件以上を `saturated`（除外推奨）と判定します。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote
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
    resolve_notification_urls,
    resolve_saturation_config,
)
from scripts.publish.notify_alert import send_alert  # noqa: E402

CANDIDATES_PATH = BASE_DIR / "config" / "candidates.yaml"
JST = timezone(timedelta(hours=9))


def clean_name(name: str) -> str:
    """検索精度向上のため、副題・英字チャンネル接頭辞・ハイフン囲み英字表記を汎用的に除去する。"""
    raw = str(name or "").strip()
    if not raw:
        return ""
    s = re.split(r"[/｜|【\[]", raw)[0].strip()
    without_prefix = re.sub(r"^[A-Za-z][A-Za-z0-9._-]{0,24}\s*Ch\.?\s+", "", s, flags=re.I).strip()
    if without_prefix:
        s = without_prefix
    without_hyphen_tag = re.sub(r"\s*-[A-Za-z0-9][A-Za-z0-9\s_.-]{0,30}-\s*", " ", s).strip()
    if without_hyphen_tag:
        s = without_hyphen_tag
    return s or raw


def flat_yt_search(query: str, limit: int = 25, *, timeout: int = 30) -> tuple[list[dict], str | None]:
    """yt-dlp でフラット検索を行い、(検索結果一覧, エラー理由または None) を返す。"""
    try:
        p = subprocess.run(
            [resolve_ytdlp_executable(), "--flat-playlist", "--dump-json", "--no-warnings", f"ytsearch{limit}:{query}"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return [], f"timeout ({timeout}s): {query}"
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


GENERIC_TAGS = {"#切り抜き", "#切り抜き動画", "#vtuber", "#新人vtuber", "#個人勢vtuber"}


def check_one(cand: dict, threshold: int) -> tuple[dict, str | None]:
    """候補 1 件の第三者切り抜き件数を調査する。検索失敗時は既存データを 0 件で上書きせず保護する。"""
    cid = cand["id"]
    short_name = clean_name(cand["name"])
    raw_tag = cand.get("clip_tag")
    clip_tag = None if (not raw_tag or raw_tag.lower() in GENERIC_TAGS) else raw_tag

    queries = []
    if clip_tag:
        queries.append(("tag", clip_tag))
    queries.append(("name_clip", f"{short_name} 切り抜き"))

    third_party_ids: dict[str, dict] = {}
    self_ids: dict[str, dict] = {}
    errors: list[str] = []

    for _qtype, q in queries:
        items, err = flat_yt_search(q, limit=25)
        if err:
            errors.append(err)
            continue
        for it in items:
            vid = it.get("id")
            if not vid:
                continue
            title = it.get("title") or ""
            ch = it.get("channel") or it.get("uploader") or ""
            ch_id = it.get("channel_id") or ""

            # Relevance check: must mention name or tag (for tag search, yt search can drift)
            tag_bare = (clip_tag or "").lstrip("#")
            relevant = (
                short_name.lower() in (title + " " + ch).lower()
                or (tag_bare and tag_bare.lower() in (title + " " + ch).lower())
            )
            if not relevant:
                continue

            is_clip_like = bool(
                re.search(r"切り抜き|切抜|clip|まとめ|名場面|shorts", title + " " + ch, re.I)
                or (tag_bare and tag_bare in title)
            )
            if not is_clip_like:
                continue

            entry = {
                "id": vid,
                "title": title,
                "channel": ch,
                "url": f"https://www.youtube.com/watch?v={vid}",
            }
            if ch_id == cid:
                self_ids[vid] = entry
            else:
                third_party_ids[vid] = entry

    now_iso = datetime.now(JST).isoformat()
    yt_search_q = clip_tag if clip_tag else f"{short_name} 切り抜き"
    x_search_q = clip_tag if clip_tag else f"{short_name} 切り抜き"

    if errors:
        joined_err = "; ".join(errors)
        existing = cand.get("clip_saturation")
        if isinstance(existing, dict) and existing.get("third_party_clip_count") is not None:
            # 通信失敗時は既存の有効な調査結果を 0 件で破壊せず保持する
            existing["last_failed_at"] = now_iso
            existing["last_check_error"] = joined_err
        else:
            cand["clip_saturation"] = {
                "checked_at": now_iso,
                "threshold": threshold,
                "third_party_clip_count": None,
                "self_clip_count": None,
                "status": "check_failed",
                "yt_search_url": f"https://www.youtube.com/results?search_query={quote(yt_search_q)}",
                "x_search_url": f"https://x.com/search?q={quote(x_search_q)}&f=live",
                "sample_third_party_clips": [],
                "last_failed_at": now_iso,
                "last_check_error": joined_err,
            }
        return cand, joined_err

    tp_count = len(third_party_ids)
    self_count = len(self_ids)
    saturated = tp_count >= threshold

    cand["clip_saturation"] = {
        "checked_at": now_iso,
        "threshold": threshold,
        "third_party_clip_count": tp_count,
        "self_clip_count": self_count,
        "status": "saturated_exclude" if saturated else "blue_ocean_ok",
        "yt_search_url": f"https://www.youtube.com/results?search_query={quote(yt_search_q)}",
        "x_search_url": f"https://x.com/search?q={quote(x_search_q)}&f=live",
        "sample_third_party_clips": list(third_party_ids.values())[:3],
    }
    return cand, None


def notify_saturation_failures(
    failures: list[tuple[str, str]],
    *,
    total_targets: int,
    alert_url: str | None,
    no_notify: bool = False,
) -> bool:
    """競合チェックでタイムアウト・検索失敗が発生した場合に 1 通の集約アラートを送信する。"""
    if not failures or no_notify or not alert_url:
        return False
    severity = "error" if len(failures) >= total_targets and total_targets > 0 else "warning"
    lines = [
        f"競合チェック対象 {total_targets} 件中 {len(failures)} 件で検索失敗／タイムアウトが発生しました（既存データは 0 件上書きせず保護済み）。"
    ]
    for name, err in failures[:10]:
        lines.append(f"- {name}: {err[:160]}")
    if len(failures) > 10:
        lines.append(f"...他 {len(failures) - 10} 件")
    return send_alert(
        alert_url,
        title="切り抜き競合チェックでタイムアウト／検索エラー発生",
        message="\n".join(lines),
        severity=severity,
        action_hint="ネットワーク状況・yt-dlp バージョンを確認し、必要に応じて check_clip_saturation.py を再実行してください。",
        source="check_clip_saturation.py",
    )


def main():
    parser = argparse.ArgumentParser(description="切り抜き競合件数チェック")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument("--threshold", type=int, default=None, help="除外ライン（第三者切り抜き件数）")
    parser.add_argument("--max-subs", type=int, default=None, help="対象登録者数上限")
    parser.add_argument("--min-subs", type=int, default=None, help="対象登録者数下限")
    parser.add_argument(
        "--allow-unknown-subs",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="登録者数が非公開/不明（null）の候補を対象に含めるか",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="共有データハブのディレクトリ（candidates.yaml を参照）")
    parser.add_argument("--candidates-path", type=Path, default=None, help="candidates.yaml の明示パス")
    parser.add_argument("--alert-url", default=None, help="異常通知先 Webhook URL（未指定時は settings.yaml から解決）")
    parser.add_argument("--no-notify", action="store_true", help="タイムアウト・エラー時の Webhook 通知をスキップ")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    cfg = resolve_saturation_config(
        settings,
        threshold=args.threshold,
        max_subscribers=args.max_subs,
        min_subscribers=args.min_subs,
        allow_unknown_subscribers=args.allow_unknown_subs,
    )
    alert_url = resolve_notification_urls(
        settings,
        legacy_upload_config_path=LEGACY_UPLOAD_CONFIG_PATH,
        cli_alert_url=args.alert_url,
    )["alert_webhook_url"]

    candidates_path = resolve_data_paths(
        settings,
        data_dir=args.data_dir,
        candidates_path=args.candidates_path,
        default_candidates_path=CANDIDATES_PATH,
    )["candidates_path"]

    if not candidates_path.exists():
        print(f"[注意] 候補ファイルが見つかりません: {candidates_path}", file=sys.stderr)
        return

    data = yaml.safe_load(candidates_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        print(f"[エラー] 候補ファイルの形式が不正です: {candidates_path}", file=sys.stderr)
        sys.exit(1)
    cands = data.get("candidates") or []
    targets = [
        c
        for c in cands
        if matches_subscriber_bounds(
            c.get("subscribers"),
            max_subscribers=cfg["max_subscribers"],
            min_subscribers=cfg["min_subscribers"],
            allow_unknown_subscribers=cfg["allow_unknown_subscribers"],
        )
    ]

    failures: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda c: check_one(c, cfg["threshold"]), targets))
    for cand, err in results:
        if err:
            failures.append((f"{cand.get('name')} ({cand.get('handle')})", err))

    candidates_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8",
    )

    print(
        f"=== 切り抜き競合チェック結果（除外ライン: 第三者 {cfg['threshold']}件以上 / "
        f"対象登録者: {cfg['min_subscribers']}〜{cfg['max_subscribers']}） ==="
    )
    for c in targets:
        s = c["clip_saturation"]
        status = s.get("status")
        if status == "check_failed":
            mark = "取得失敗"
        elif status == "saturated_exclude":
            mark = "除外推奨"
        else:
            mark = "OK(少)"
        tp_label = f"{s['third_party_clip_count']}件" if s.get("third_party_clip_count") is not None else "取得失敗"
        self_label = f"{s['self_clip_count']}件" if s.get("self_clip_count") is not None else "-"
        print(
            f"[{mark}] {c['name']} ({c['handle']}) | 登録者:{c['subscribers']} | "
            f"タグ:{c.get('clip_tag')} | 第三者:{tp_label} / 本人:{self_label}"
        )
        if s.get("last_check_error"):
            print(f"   [WARN] 直近エラー: {s['last_check_error'][:140]}")
        print(f"   YouTube検索: {s['yt_search_url']}")
        print(f"   Xタグ検索  : {s['x_search_url']}")

    if failures:
        print(f"\n[警告] 競合チェックで {len(failures)}/{len(targets)} 件の検索失敗・タイムアウトが発生しました。", file=sys.stderr)
        notify_saturation_failures(
            failures,
            total_targets=len(targets),
            alert_url=alert_url,
            no_notify=args.no_notify,
        )


if __name__ == "__main__":
    main()
