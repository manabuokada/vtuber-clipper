#!/usr/bin/env python3
"""内部向け異常アラート通知および平時疎通監視（--check / --heartbeat）の共通モジュール＆CLI（Issue #17）。

OAuth 失効・YouTube API エラー・定例実行異常などを、
`config/settings.yaml` の `notifications.alert_webhook_url`
（未設定時は `notify_webhook_url` / `config/upload_config.json` へ自動フォールバック）へ送信する。
また、`--check` でメッセージ非送信のサイレント疎通チェック、`--heartbeat` で週次生存確認レポート送信を行える。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

import requests

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.runtime import resolve_ytdlp_executable  # noqa: E402
from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    LEGACY_UPLOAD_CONFIG_PATH,
    load_settings,
    resolve_contact_config,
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

DISCORD_WEBHOOK_PATH_RE = re.compile(r"(/api/webhooks/[^/\s'\"]+)/[^/\s'\"]+")
SLACK_WEBHOOK_PATH_RE = re.compile(r"(/services/[^/\s'\"]+/[^/\s'\"]+)/[^/\s'\"]+")


@dataclass
class HealthCheckItem:
    """単一エンドポイントの疎通確認結果。"""

    name: str
    ok: bool
    detail: str


def mask_webhook_url(url: str) -> str:
    """ログ出力時に Webhook URL の秘密トークン部分をマスクする。"""
    if not url:
        return ""
    masked = DISCORD_WEBHOOK_PATH_RE.sub(r"\1/***", url)
    masked = SLACK_WEBHOOK_PATH_RE.sub(r"\1/***", masked)
    if masked == url:
        parsed = urlparse(url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}/***"
    return masked


def sanitize_error_message(err: BaseException | str, secret_urls: list[str] | None = None) -> str:
    """例外文字列に含まれる Webhook URL や秘密パスをマスクして安全なエラー文字列を返す。"""
    text = str(err)
    for url in secret_urls or []:
        if not url:
            continue
        text = text.replace(url, mask_webhook_url(url))
        parsed = urlparse(url)
        if parsed.path and len(parsed.path) > 4:
            text = text.replace(parsed.path, "/***")
    text = DISCORD_WEBHOOK_PATH_RE.sub(r"\1/***", text)
    text = SLACK_WEBHOOK_PATH_RE.sub(r"\1/***", text)
    return text


def detect_webhook_provider(webhook_url: str) -> str:
    """Webhook URL のホスト名からプロバイダ（discord / slack / ntfy / generic）を厳密判定する。"""
    host = (urlparse(str(webhook_url or "")).hostname or "").strip().lower().rstrip(".")
    if host in {"discord.com", "discordapp.com"} or host.endswith((".discord.com", ".discordapp.com")):
        return "discord"
    if host == "hooks.slack.com":
        return "slack"
    if host == "ntfy.sh" or host.endswith(".ntfy.sh") or host.startswith("ntfy."):
        return "ntfy"
    return "generic"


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
    provider = detect_webhook_provider(webhook_url)

    if provider == "discord":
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

    if provider == "slack":
        lines = [f"*[{label}] {title}*", f"• 発生元: `{source}`", message]
        if action_hint:
            lines.append(f"• 推奨アクション: {action_hint}")
        return "json", {"text": "\n".join(lines)}, {}

    if provider == "ntfy":
        body_lines = [message]
        if action_hint:
            body_lines.append(f"対処: {action_hint}")
        headers = {
            "Title": f"[{label}] {title}"[:200],
            "Priority": "high" if sev == "error" else "default",
            "Tags": "rotating_light" if sev == "error" else ("white_check_mark" if sev == "info" else "warning"),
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
    """異常アラートを Webhook URL へ送信する（エラーログには秘密URLを含めない）。"""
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
        safe_body = sanitize_error_message(resp.text[:200], [webhook_url])
        print(f"[注意] 異常アラート送信に失敗しました (HTTP {resp.status_code}): {safe_body}", file=sys.stderr)
        return False
    except Exception as e:
        safe_err = sanitize_error_message(e, [webhook_url])
        print(f"[注意] 異常アラート送信中にエラーが発生しました: {safe_err}", file=sys.stderr)
        return False


def check_webhook_health(webhook_url: str | None, *, timeout: int = 10) -> HealthCheckItem:
    """メッセージを投稿せずに Webhook の有効性をサイレント確認する。"""
    if not webhook_url:
        return HealthCheckItem(name="異常アラート Webhook", ok=False, detail="未設定")

    host = (urlparse(webhook_url).hostname or "").lower()
    if detect_webhook_provider(webhook_url) == "discord":
        try:
            resp = requests.get(webhook_url, timeout=timeout)
            if resp.status_code == 200:
                return HealthCheckItem(name="異常アラート Webhook", ok=True, detail=f"OK ({host}, HTTP 200)")
            return HealthCheckItem(
                name="異常アラート Webhook",
                ok=False,
                detail=f"応答異常 ({host}, HTTP {resp.status_code})",
            )
        except Exception as e:
            return HealthCheckItem(
                name="異常アラート Webhook",
                ok=False,
                detail=f"通信失敗 ({sanitize_error_message(e, [webhook_url])})",
            )

    # Discord 以外の Webhook は GET でメッセージ非送信疎通ができないため URL 形式のみ検証
    parsed = urlparse(webhook_url)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return HealthCheckItem(name="異常アラート Webhook", ok=True, detail=f"設定済み ({host})")
    return HealthCheckItem(name="異常アラート Webhook", ok=False, detail="URL 形式が不正です")


def check_contact_url_health(contact_url: str | None, *, timeout: int = 10) -> HealthCheckItem:
    """外部向け通報フォーム URL（contact.url）が HTTP 200 で公開中か確認する。"""
    if not contact_url:
        return HealthCheckItem(name="外部向け通報窓口 URL", ok=False, detail="未設定（config/settings.yaml の contact.url）")
    host = (urlparse(contact_url).hostname or "").lower()
    try:
        resp = requests.get(contact_url, timeout=timeout, allow_redirects=True)
        if 200 <= resp.status_code < 300:
            return HealthCheckItem(name="外部向け通報窓口 URL", ok=True, detail=f"OK ({host}, HTTP {resp.status_code})")
        return HealthCheckItem(
            name="外部向け通報窓口 URL",
            ok=False,
            detail=f"応答異常 ({host}, HTTP {resp.status_code})",
        )
    except Exception as e:
        return HealthCheckItem(
            name="外部向け通報窓口 URL",
            ok=False,
            detail=f"通信失敗 ({sanitize_error_message(e, [contact_url])})",
        )


def run_health_checks(
    settings: dict[str, Any],
    *,
    legacy_upload_config_path: Path | None = None,
    cli_alert_url: str | None = None,
    timeout: int = 10,
) -> list[HealthCheckItem]:
    """異常アラート Webhook と外部通報窓口 URL の疎通チェックを一括実行する。"""
    urls = resolve_notification_urls(
        settings,
        legacy_upload_config_path=legacy_upload_config_path or LEGACY_UPLOAD_CONFIG_PATH,
        cli_alert_url=cli_alert_url,
    )
    ccfg = resolve_contact_config(settings)
    return [
        check_webhook_health(urls["alert_webhook_url"], timeout=timeout),
        check_contact_url_health(ccfg["url"], timeout=timeout),
    ]


def get_ytdlp_version() -> str:
    """ローカルの yt-dlp バージョンを取得する（取得失敗時は unknown）。"""
    try:
        p = subprocess.run([resolve_ytdlp_executable(), "--version"], capture_output=True, text=True, timeout=5)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except Exception:
        pass
    return "unknown"


def build_heartbeat_report(
    checks: list[HealthCheckItem],
    *,
    ytdlp_version: str = "",
) -> tuple[str, str, str]:
    """疎通チェック結果から週次ハートビート通知の (severity, title, message) を組み立てる。"""
    all_ok = all(item.ok for item in checks)
    severity = "info" if all_ok else "warning"
    title = "定期ヘルスチェック（正常）" if all_ok else "定期ヘルスチェック（要確認項目あり）"
    lines = [f"- {'[OK]' if item.ok else '[NG]'} {item.name}: {item.detail}" for item in checks]
    if ytdlp_version:
        lines.append(f"- [INFO] yt-dlp: {ytdlp_version}")
    return severity, title, "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="内部向け異常アラート送信・疎通監視 CLI")
    parser.add_argument("--title", default=None, help="アラート件名（通常送信時は必須）")
    parser.add_argument("--message", default=None, help="エラー詳細・発生内容（通常送信時は必須）")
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
    parser.add_argument("--check", action="store_true", help="メッセージ非送信で Webhook・通報窓口URL のサイレント疎通チェックのみ実行")
    parser.add_argument("--heartbeat", action="store_true", help="疎通チェックを実行し、生存確認レポート（ハートビート）を1通送信")
    parser.add_argument("--dry-run", action="store_true", help="送信せずペイロード内容のみ確認")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    urls = resolve_notification_urls(
        settings,
        legacy_upload_config_path=LEGACY_UPLOAD_CONFIG_PATH,
        cli_alert_url=args.alert_url,
    )
    target_url = urls["alert_webhook_url"]

    if args.check:
        checks = run_health_checks(settings, cli_alert_url=args.alert_url)
        print("=== サイレント疎通チェック結果 ===")
        for item in checks:
            print(f"  [{'OK' if item.ok else 'NG'}] {item.name}: {item.detail}")
        return 0 if all(item.ok for item in checks) else 1

    if args.heartbeat:
        if not target_url:
            print(
                "[エラー] 異常アラート先 Webhook URL が未設定のためハートビートを送信できません。",
                file=sys.stderr,
            )
            return 1
        checks = run_health_checks(settings, cli_alert_url=args.alert_url)
        sev, title, msg = build_heartbeat_report(checks, ytdlp_version=get_ytdlp_version())
        action = "" if sev == "info" else "NG になっている設定・エンドポイントを確認してください（docs/incident_runbook.md 参照）。"
        if args.dry_run:
            _, payload, _ = build_alert_payload(
                target_url, title=title, message=msg, severity=sev, action_hint=action, source="notify_alert.py --heartbeat"
            )
            print("=== HEARTBEAT DRY RUN ===")
            print(payload.decode("utf-8") if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        ok = send_alert(
            target_url,
            title=title,
            message=msg,
            severity=sev,
            action_hint=action,
            source="notify_alert.py --heartbeat",
        )
        return 0 if (ok and all(item.ok for item in checks)) else 1

    if not args.title or not args.message:
        parser.error("通常送信時は --title と --message が必須です（疎通確認のみなら --check または --heartbeat を指定してください）。")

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
