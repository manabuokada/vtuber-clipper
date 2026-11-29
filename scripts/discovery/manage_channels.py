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


def cmd_list():
    ch = load_yaml(CHANNELS_PATH, "channels")["channels"]
    cand = load_yaml(CANDIDATES_PATH, "candidates")["candidates"]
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


def cmd_approve(target: str):
    ch_data = load_yaml(CHANNELS_PATH, "channels")
    cand_data = load_yaml(CANDIDATES_PATH, "candidates")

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

    save_yaml(CHANNELS_PATH, ch_data)
    save_yaml(CANDIDATES_PATH, cand_data)
    print(f"承認しました → channels.yaml に追加: {approved['name']} ({approved['handle']})")


def cmd_reject(target: str, reason: str):
    cand_data = load_yaml(CANDIDATES_PATH, "candidates")
    _, item = find_item(cand_data["candidates"], target)
    if item is None:
        print(f"[エラー] 候補が見つかりません: {target}", file=sys.stderr)
        sys.exit(1)
    item["status"] = "rejected"
    item["reject_reason"] = reason
    save_yaml(CANDIDATES_PATH, cand_data)
    print(f"却下しました: {item['name']} ({item.get('handle')})")


def cmd_set_tags(target: str, default_tags: list[str] | None, category_tags: list[str] | None):
    """承認済みチャンネルの default_tags / category_tags を設定・更新する。"""
    ch_data = load_yaml(CHANNELS_PATH, "channels")
    _, item = find_item(ch_data["channels"], target)
    if item is None:
        print(f"[エラー] 承認済みチャンネルが見つかりません: {target}", file=sys.stderr)
        sys.exit(1)
    if default_tags is not None:
        item["default_tags"] = normalize_tag_list(default_tags)
    if category_tags is not None:
        item["category_tags"] = normalize_tag_list(category_tags)
    save_yaml(CHANNELS_PATH, ch_data)
    print(
        f"タグを更新しました: {item['name']} ({item.get('handle')}) | "
        f"default_tags={item.get('default_tags', [])} | category_tags={item.get('category_tags', [])}"
    )


def main():
    parser = argparse.ArgumentParser(description="切り抜き対象チャンネル管理")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_app = sub.add_parser("approve")
    p_app.add_argument("target", help="channel_id / handle / name")
    p_rej = sub.add_parser("reject")
    p_rej.add_argument("target", help="channel_id / handle / name")
    p_rej.add_argument("--reason", default="")
    p_tags = sub.add_parser("set-tags", help="承認済みチャンネルの固有タグ・管理用分類タグを更新")
    p_tags.add_argument("target", help="channel_id / handle / name")
    p_tags.add_argument("--default-tags", nargs="*", default=None, help="YouTube投稿用のチャンネル固有タグ（スペースまたはカンマ区切り）")
    p_tags.add_argument("--category-tags", nargs="*", default=None, help="管理用の分類タグ（雑談・ゲーム等）")
    args = parser.parse_args()

    if args.cmd == "list":
        cmd_list()
    elif args.cmd == "approve":
        cmd_approve(args.target)
    elif args.cmd == "reject":
        cmd_reject(args.target, args.reason)
    elif args.cmd == "set-tags":
        cmd_set_tags(args.target, args.default_tags, args.category_tags)


if __name__ == "__main__":
    main()
