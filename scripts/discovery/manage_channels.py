#!/usr/bin/env python3
"""
許可チャンネル（config/channels.yaml）と候補リスト（config/candidates.yaml）を管理するCLI。

使い方:
  ./.venv/bin/python scripts/discovery/manage_channels.py list
  ./.venv/bin/python scripts/discovery/manage_channels.py approve <channel_id_or_handle>
  ./.venv/bin/python scripts/discovery/manage_channels.py reject <channel_id_or_handle> --reason "..."
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import sys
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    load_settings,
    resolve_data_paths,
)

CHANNELS_PATH = BASE_DIR / "config" / "channels.yaml"
CANDIDATES_PATH = BASE_DIR / "config" / "candidates.yaml"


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


def find_item(items: list[dict], query: str) -> tuple[int, dict | None]:
    q = query.strip().lower()
    for idx, item in enumerate(items):
        for field in ("id", "handle", "name"):
            val = str(item.get(field) or "").lower()
            if val == q or (field == "handle" and val.lstrip("@") == q.lstrip("@")):
                return idx, item
    return -1, None


def normalize_tag_list(values: list[str] | None) -> list[str]:
    """カンマ区切りまたは複数指定されたタグ一覧から # を除去し重複排除する。"""
    seen: set[str] = set()
    result: list[str] = []
    for raw in values or []:
        for part in str(raw).split(","):
            s = part.strip()
            while s.startswith(("#", "＃")):
                s = s[1:].strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                result.append(s)
    return result


def build_initial_default_tags(name: str, clip_tag: str | None = None) -> list[str]:
    """承認時に配信者名と clip_tag からチャンネル固有タグ（default_tags）の初期値を生成する。"""
    candidates: list[str] = []
    if clip_tag:
        candidates.append(clip_tag)
    if name:
        candidates.append(name.strip())
    return normalize_tag_list(candidates)


def cmd_list(
    *,
    channels_path: Path | None = None,
    candidates_path: Path | None = None,
):
    ch_path = channels_path or CHANNELS_PATH
    cand_path = candidates_path or CANDIDATES_PATH
    ch = load_yaml(ch_path, "channels")["channels"]
    cand = load_yaml(cand_path, "candidates")["candidates"]
    print(f"=== 承認済みチャンネル ({len(ch)}件) ===")
    for c in ch:
        extra_parts: list[str] = []
        if c.get("clip_tag"):
            extra_parts.append(f"clip={c['clip_tag']}")
        if c.get("default_tags"):
            extra_parts.append(f"tags={','.join(c['default_tags'])}")
        if c.get("category_tags"):
            extra_parts.append(f"cat={','.join(c['category_tags'])}")
        suffix = f" | {' / '.join(extra_parts)}" if extra_parts else ""
        print(f"  [{c.get('status')}] {c.get('name')} ({c.get('handle')}) | {c.get('id')}{suffix}")
    pending = [c for c in cand if c.get("status") == "pending_review"]
    rejected = [c for c in cand if c.get("status") == "rejected"]
    print(f"\n=== 確認待ち候補 ({len(pending)}件) ===")
    for c in pending:
        print(
            f"  [pending] {c.get('name')} ({c.get('handle')}) | subs={c.get('subscribers')} | "
            f"ja_sub={c.get('has_ja_subs')} | chat={c.get('has_live_chat')}"
        )
    if rejected:
        print(f"\n=== 却下済み ({len(rejected)}件) ===")
        for c in rejected:
            print(f"  [rejected] {c.get('name')} ({c.get('handle')}) : {c.get('reject_reason', '')}")


def cmd_approve(
    target: str,
    *,
    channels_path: Path | None = None,
    candidates_path: Path | None = None,
):
    ch_path = channels_path or CHANNELS_PATH
    cand_path = candidates_path or CANDIDATES_PATH
    if ch_path.resolve() == cand_path.resolve():
        print(
            f"[エラー] channels_path と candidates_path に同一ファイルは指定できません: {ch_path}",
            file=sys.stderr,
        )
        sys.exit(1)
    ch_data = load_yaml(ch_path, "channels")
    cand_data = load_yaml(cand_path, "candidates")

    idx, item = find_item(cand_data["candidates"], target)
    if item is None:
        print(f"[エラー] 候補が見つかりません: {target}", file=sys.stderr)
        sys.exit(1)

    _, existing = find_item(ch_data["channels"], item["id"])
    if existing is not None:
        print(f"既に承認済みです: {existing['name']}")
        return

    approved = {
        "id": item["id"],
        "name": item["name"],
        "handle": item.get("handle"),
        "channel_url": item.get("channel_url"),
        "status": "approved",
        "approved_at": date.today().isoformat(),
        "guideline_source": item.get("guideline_source"),
        "guideline_excerpt": item.get("guideline_excerpt", []),
        "evidence": item.get("evidence"),
        "clip_tag": item.get("clip_tag"),
        "default_tags": build_initial_default_tags(item["name"], item.get("clip_tag")),
        "category_tags": [],
        "rules": {
            "required_credit": "元配信URL・チャンネルURLを概要欄に明記",
            "exclude": ["メンバーシップ限定", "歌枠・楽曲権利あり", "切り抜き禁止指定枠"],
        },
        "credit_template": (
            f"▼元チャンネル：{item['name']}\n"
            f"{item.get('channel_url')}\n\n"
            "▼元配信\n{source_url}\n"
            + (f"\n{item['clip_tag']}\n" if item.get("clip_tag") else "")
        ),
    }
    ch_data["channels"].append(approved)
    cand_data["candidates"].pop(idx)

    save_yaml(ch_path, ch_data)
    save_yaml(cand_path, cand_data)
    print(f"承認しました → channels.yaml に追加: {approved['name']} ({approved['handle']})")


def cmd_reject(
    target: str,
    reason: str,
    *,
    candidates_path: Path | None = None,
):
    cand_path = candidates_path or CANDIDATES_PATH
    cand_data = load_yaml(cand_path, "candidates")
    _, item = find_item(cand_data["candidates"], target)
    if item is None:
        print(f"[エラー] 候補が見つかりません: {target}", file=sys.stderr)
        sys.exit(1)
    item["status"] = "rejected"
    item["reject_reason"] = reason
    save_yaml(cand_path, cand_data)
    print(f"却下しました: {item['name']} ({item.get('handle')})")


def cmd_set_tags(
    target: str,
    default_tags: list[str] | None,
    category_tags: list[str] | None,
    *,
    channels_path: Path | None = None,
):
    """承認済みチャンネルの default_tags / category_tags を設定・更新する。"""
    ch_path = channels_path or CHANNELS_PATH
    ch_data = load_yaml(ch_path, "channels")
    _, item = find_item(ch_data["channels"], target)
    if item is None:
        print(f"[エラー] 承認済みチャンネルが見つかりません: {target}", file=sys.stderr)
        sys.exit(1)
    if default_tags is not None:
        item["default_tags"] = normalize_tag_list(default_tags)
    if category_tags is not None:
        item["category_tags"] = normalize_tag_list(category_tags)
    save_yaml(ch_path, ch_data)
    print(
        f"タグを更新しました: {item['name']} ({item.get('handle')}) | "
        f"default_tags={item.get('default_tags', [])} | category_tags={item.get('category_tags', [])}"
    )


def _add_path_args(p: argparse.ArgumentParser, *, suppress_defaults: bool = False) -> None:
    d_settings = argparse.SUPPRESS if suppress_defaults else DEFAULT_SETTINGS_PATH
    d_none = argparse.SUPPRESS if suppress_defaults else None
    p.add_argument(
        "--settings",
        type=Path,
        default=d_settings,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    p.add_argument("--data-dir", type=Path, default=d_none, help="共有データハブのディレクトリ")
    p.add_argument("--channels-path", type=Path, default=d_none, help="channels.yaml の明示パス")
    p.add_argument("--candidates-path", type=Path, default=d_none, help="candidates.yaml の明示パス")


def main():
    parser = argparse.ArgumentParser(description="切り抜き対象チャンネル管理")
    _add_path_args(parser, suppress_defaults=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list")
    _add_path_args(p_list, suppress_defaults=True)
    p_app = sub.add_parser("approve")
    p_app.add_argument("target", help="channel_id / handle / name")
    _add_path_args(p_app, suppress_defaults=True)
    p_rej = sub.add_parser("reject")
    p_rej.add_argument("target", help="channel_id / handle / name")
    p_rej.add_argument("--reason", default="")
    _add_path_args(p_rej, suppress_defaults=True)
    p_tags = sub.add_parser("set-tags", help="承認済みチャンネルの固有タグ・管理用分類タグを更新")
    p_tags.add_argument("target", help="channel_id / handle / name")
    p_tags.add_argument("--default-tags", nargs="*", default=None, help="YouTube投稿用のチャンネル固有タグ（スペースまたはカンマ区切り）")
    p_tags.add_argument("--category-tags", nargs="*", default=None, help="管理用の分類タグ（雑談・ゲーム等）")
    _add_path_args(p_tags, suppress_defaults=True)
    args = parser.parse_args()

    settings = load_settings(args.settings)
    resolved = resolve_data_paths(
        settings,
        data_dir=args.data_dir,
        channels_path=args.channels_path,
        candidates_path=args.candidates_path,
        default_channels_path=CHANNELS_PATH,
        default_candidates_path=CANDIDATES_PATH,
    )
    channels_path = resolved["channels_path"]
    candidates_path = resolved["candidates_path"]

    if args.cmd == "list":
        cmd_list(channels_path=channels_path, candidates_path=candidates_path)
    elif args.cmd == "approve":
        cmd_approve(args.target, channels_path=channels_path, candidates_path=candidates_path)
    elif args.cmd == "reject":
        cmd_reject(args.target, args.reason, candidates_path=candidates_path)
    elif args.cmd == "set-tags":
        cmd_set_tags(args.target, args.default_tags, args.category_tags, channels_path=channels_path)


if __name__ == "__main__":
    main()
