#!/usr/bin/env python3
"""内部向け異常アラート通知の共通モジュール＆CLI（Issue #17）。

OAuth 失効・YouTube API エラー・定例実行異常などを、
`config/settings.yaml` の `notifications.alert_webhook_url`
（未設定時は `notify_webhook_url` / `config/upload_config.json` へ自動フォールバック）へ送信する。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlparse

import requests

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    LEGACY_UPLOAD_CONFIG_PATH,
    load_settings,
    resolve_notification_urls,
)

SEVERITY_COLORS = {
    "error": 0xED4245,    # Red
    "warning": 0xFEE75C,  # Yellow
    "info": 0x5865F2,     # Blurple
}

SEVERITY_LABELS = {
    "error": "ERROR",
    "warning": "WARNING",
    "info": "INFO",
}


def build_alert_payload(
    webhook_url: str,
    *,
    title: str,
    message: str,
    severity: str = "error",
    action_hint: str = "",
    source: str = "vtuber-clipper",
) -> tuple[str, dict[str, Any] | bytes, dict[str, str]]:
    """Webhook 種別（Discord / Slack / ntfy / 汎用）に応じた送信ペイロードを構築する。"""
    sev = severity if severity in SEVERITY_COLORS else "error"
    label = SEVERITY_LABELS[sev]
    host = (urlparse(webhook_url).hostname or "").lower()

    if "discord.com" in host or "discordapp.com" in host:
        fields = [{"name": "発生元", "value": source, "inline": True}]
        if action_hint:
            fields.append({"name": "推奨アクション", "value": action_hint[:1000], "inline": False})
        payload: dict[str, Any] = {
            "embeds": [
                {
                    "title": f"[{label}] {title}"[:250],
                    "description": message[:3800],
                    "color": SEVERITY_COLORS[sev],
                    "fields": fields,
                }
            ]
        }
        return "json", payload, {}

    if "hooks.slack.com" in host:
        lines = [f"*[{label}] {title}*", f"• 発生元: `{source}`", message]
        if action_hint:
            lines.append(f"• 推奨アクション: {action_hint}")
        return "json", {"text": "\n".join(lines)}, {}

    if "ntfy.sh" in host or host.startswith("ntfy."):
        body_lines = [message]
        if action_hint:
            body_lines.append(f"対処: {action_hint}")
        headers = {
            "Title": f"[{label}] {title}"[:200],
            "Priority": "high" if sev == "error" else "default",
            "Tags": "rotating_light" if sev == "error" else "warning",
        }
        return "data", "\n".join(body_lines).encode("utf-8"), headers

    generic = {
        "event": "pipeline_alert",
        "severity": sev,
        "source": source,
        "title": title,
        "message": message,
        "action_hint": action_hint,
    }
    return "json", generic, {}


def send_alert(
    webhook_url: str,
    *,
    title: str,
    message: str,
    severity: str = "error",
    action_hint: str = "",
    source: str = "vtuber-clipper",
    timeout: int = 15,
) -> bool:
    """異常アラートを Webhook URL へ送信する。"""
    mode, payload, headers = build_alert_payload(
        webhook_url,
        title=title,
        message=message,
        severity=severity,
        action_hint=action_hint,
        source=source,
    )
    host = (urlparse(webhook_url).hostname or "").lower()
    try:
        if mode == "json":
            resp = requests.post(webhook_url, json=payload, headers=headers, timeout=timeout)
        else:
            resp = requests.post(webhook_url, data=payload, headers=headers, timeout=timeout)
        if 200 <= resp.status_code < 300:
            print(f"異常アラート送信完了 ({host})")
            return True
        print(f"[注意] 異常アラート送信に失敗しました (HTTP {resp.status_code}): {resp.text[:200]}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"[注意] 異常アラート送信中にエラーが発生しました: {e}", file=sys.stderr)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="内部向け異常アラート送信 CLI")
    parser.add_argument("--title", required=True, help="アラート件名")
    parser.add_argument("--message", required=True, help="エラー詳細・発生内容")
    parser.add_argument("--action", default="", help="推奨する対処手順（任意）")
    parser.add_argument("--severity", choices=["error", "warning", "info"], default="error", help="重要度")
    parser.add_argument("--source", default="vtuber-clipper", help="発生元スクリプト名等")
    parser.add_argument("--alert-url", default=None, help="送信先 Webhook URL（未指定時は settings.yaml / 環境変数から解決）")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument("--dry-run", action="store_true", help="送信せずペイロード内容のみ確認")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    urls = resolve_notification_urls(
        settings,
        legacy_upload_config_path=LEGACY_UPLOAD_CONFIG_PATH,
        cli_alert_url=args.alert_url,
    )
    target_url = urls["alert_webhook_url"]
    if not target_url:
        print(
            "[エラー] 異常アラート先 Webhook URL が未設定です。\n"
            "config/settings.yaml の notifications.alert_webhook_url（または notify_webhook_url）を設定してください。",
            file=sys.stderr,
        )
        return 1

    if args.dry_run:
        mode, payload, headers = build_alert_payload(
            target_url,
            title=args.title,
            message=args.message,
            severity=args.severity,
            action_hint=args.action,
            source=args.source,
        )
        host = (urlparse(target_url).hostname or "").lower()
        print(f"=== ALERT DRY RUN ({host}) ===")
        print(f"Mode   : {mode}")
        if headers:
            print(f"Headers: {json.dumps(headers, ensure_ascii=False)}")
        if isinstance(payload, bytes):
            print(payload.decode("utf-8"))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    ok = send_alert(
        target_url,
        title=args.title,
        message=args.message,
        severity=args.severity,
        action_hint=args.action,
        source=args.source,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
