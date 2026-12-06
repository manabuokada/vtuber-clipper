#!/usr/bin/env python3
"""
Stage 2: candidates.yaml 内の未精査候補（Stage 1 通過分）のみを対象に、
yt-dlp で日本語字幕（has_ja_subs）およびライブチャットリプレイ（has_live_chat）の有無を補完する CLI。

使い方:
  ./.venv/bin/python scripts/discovery/enrich_candidates.py
  ./.venv/bin/python scripts/discovery/enrich_candidates.py --data-dir /path/to/data_hub
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from typing import Any
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    load_settings,
    resolve_data_paths,
)
from scripts.discovery.discover_candidates import CANDIDATES_PATH, inspect_video  # noqa: E402

JST = timezone(timedelta(hours=9))


def load_candidates(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "candidates": []}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.setdefault("version", 1)
    data.setdefault("candidates", [])
    return data


def save_candidates(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8",
    )


def enrich_pending_candidates(
    candidates: list[dict[str, Any]],
    *,
    inspect_fn=inspect_video,
    force: bool = False,
) -> dict[str, int]:
    """未精査の pending_review 候補に対して yt-dlp で字幕・チャット有無を補完する。"""
    summary = {"target": 0, "enriched": 0, "skipped_unavailable": 0}
    now_iso = datetime.now(JST).isoformat()

    for cand in candidates:
        if cand.get("status") != "pending_review":
            continue
        if not force and cand.get("has_ja_subs") is not None and cand.get("has_live_chat") is not None:
            continue

        sample = cand.get("sample_video") or {}
        vid = sample.get("id")
        if not vid:
            cand["enrich_status"] = "no_sample_video"
            cand["enriched_at"] = now_iso
            summary["skipped_unavailable"] += 1
            continue

        summary["target"] += 1
        try:
            meta = inspect_fn(vid)
        except Exception:
            meta = None

        if not meta or meta.get("live_status") in {"is_upcoming", "is_live"}:
            cand["enrich_status"] = "pending_archive"
            cand["enriched_at"] = now_iso
            summary["skipped_unavailable"] += 1
            continue

        cand["has_ja_subs"] = "ja" in (meta.get("subtitles") or {}) or "ja" in (meta.get("automatic_captions") or {})
        cand["has_live_chat"] = "live_chat" in (meta.get("subtitles") or {})
        cand["enrich_status"] = "ok"
        cand["enriched_at"] = now_iso
        summary["enriched"] += 1

    return summary


ENRICH_FIELDS = ("has_ja_subs", "has_live_chat", "enrich_status", "enriched_at")


def merge_enriched_fields(
    latest_candidates: list[dict[str, Any]],
    updated_candidates: list[dict[str, Any]],
) -> None:
    """再読み込みした候補一覧に対し、Stage 2 が更新したフィールドのみを id 照合でマージする。"""
    updated_by_id = {c["id"]: c for c in updated_candidates if c.get("id") and "enriched_at" in c}
    for cand in latest_candidates:
        src = updated_by_id.get(cand.get("id"))
        if not src:
            continue
        for field in ENRICH_FIELDS:
            if field in src:
                cand[field] = src[field]


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 2: 未精査候補の字幕・チャット有無を yt-dlp で補完")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="共有データハブのディレクトリ（candidates.yaml を参照）")
    parser.add_argument("--candidates-path", type=Path, default=None, help="candidates.yaml の明示パス")
    parser.add_argument("--force", action="store_true", help="すでに精査済みの候補も再チェックする")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    cand_path = resolve_data_paths(
        settings,
        data_dir=args.data_dir,
        candidates_path=args.candidates_path,
        default_candidates_path=CANDIDATES_PATH,
    )["candidates_path"]
    data = load_candidates(cand_path)
    summary = enrich_pending_candidates(data["candidates"], force=args.force)
    # 並行編集（承認・却下等）を失わないよう保存直前に再読み込みし、更新フィールドのみマージする
    latest_data = load_candidates(cand_path)
    merge_enriched_fields(latest_data["candidates"], data["candidates"])
    save_candidates(cand_path, latest_data)
    print(
        f"Stage 2 精査完了: target={summary['target']}, "
        f"enriched={summary['enriched']}, skipped_unavailable={summary['skipped_unavailable']}"
    )


if __name__ == "__main__":
    main()
