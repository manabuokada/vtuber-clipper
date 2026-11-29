"""外部向け通報窓口・概要欄自動挿入・異常アラート先フォールバック（Issue #17）のユニットテスト。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import settings as st  # noqa: E402
from scripts.publish import metadata_utils as mu  # noqa: E402
from scripts.publish import notify_alert as na  # noqa: E402


class ReportingContactAndAlertsTest(unittest.TestCase):
    """通報窓口の必須チェック・自動追記・異常アラート URL 解決とペイロード構築を検証する。"""

    def test_missing_contact_url_blocks_upload_by_default(self) -> None:
        """contact.url が未設定の場合、デフォルト設定（require_on_upload=True）では必須エラーとなり停止できること。"""
        settings = st.load_settings(Path("/nonexistent/settings.yaml"))
        meta = {
            "title": "テスト切り抜き #Shorts",
            "description": "▼元配信\nhttps://www.youtube.com/watch?v=VIDEO000010\n",
            "tags": ["テスト"],
        }
        with patch.dict(os.environ, {}, clear=True):
            res = mu.prepare_and_validate_metadata(meta, settings=settings)

        self.assertTrue(any("contact.url" in e for e in res.errors))
        self.assertFalse(res.contact_notice_added)

    def test_contact_notice_auto_appended_once_without_duplication(self) -> None:
        """contact.url 設定時は概要欄へ案内文が自動追記され、再実行しても重複追記されないこと。"""
        settings = st.load_settings(Path("/nonexistent/settings.yaml"))
        form_url = "https://docs.google.com/forms/d/e/EXAMPLE_FORM_123/viewform"
        settings["contact"]["url"] = form_url
        meta = {
            "title": "テスト切り抜き #Shorts",
            "description": "▼元配信\nhttps://www.youtube.com/watch?v=VIDEO000011\n",
            "tags": ["テスト"],
        }

        # 1回目: 概要欄へ自動追記されること
        res1 = mu.prepare_and_validate_metadata(meta, settings=settings)
        self.assertEqual(res1.errors, [])
        self.assertTrue(res1.contact_notice_added)
        self.assertEqual(res1.meta["description"].count(form_url), 1)

        # 2回目: 既に記載済みのため重複追記されないこと
        res2 = mu.prepare_and_validate_metadata(res1.meta, settings=settings)
        self.assertEqual(res2.errors, [])
        self.assertFalse(res2.contact_notice_added)
        self.assertEqual(res2.meta["description"].count(form_url), 1)

    def test_notification_and_alert_webhook_fallback_priority(self) -> None:
        """alert_webhook_url 未設定時は notify_webhook_url（および旧 upload_config.json）へフォールバックすること。"""
        with tempfile.TemporaryDirectory() as tmp:
            legacy_path = Path(tmp) / "upload_config.json"
            legacy_path.write_text(
                json.dumps({"notify_webhook_url": "https://discord.com/api/webhooks/legacy/token"}),
                encoding="utf-8",
            )
            settings = st.load_settings(Path("/nonexistent/settings.yaml"))

            # settings.yaml 未設定時は旧 upload_config.json の notify_webhook_url を継承し、alert もそこへフォールバックすること
            with patch.dict(os.environ, {}, clear=True):
                urls_legacy = st.resolve_notification_urls(settings, legacy_upload_config_path=legacy_path)
            self.assertEqual(urls_legacy["notify_webhook_url"], "https://discord.com/api/webhooks/legacy/token")
            self.assertEqual(urls_legacy["alert_webhook_url"], "https://discord.com/api/webhooks/legacy/token")

            # settings.yaml に alert_webhook_url を個別設定した場合は通常通知と分離されること
            settings["notifications"]["notify_webhook_url"] = "https://discord.com/api/webhooks/normal/token"
            settings["notifications"]["alert_webhook_url"] = "https://discord.com/api/webhooks/alert/token"
            with patch.dict(os.environ, {}, clear=True):
                urls_split = st.resolve_notification_urls(settings, legacy_upload_config_path=legacy_path)
            self.assertEqual(urls_split["notify_webhook_url"], "https://discord.com/api/webhooks/normal/token")
            self.assertEqual(urls_split["alert_webhook_url"], "https://discord.com/api/webhooks/alert/token")

    def test_build_alert_payload_supports_discord_slack_ntfy_and_generic(self) -> None:
        """Discord / Slack / ntfy / 汎用 Webhook それぞれに対応した異常アラートペイロードを生成できること。"""
        mode, payload, _ = na.build_alert_payload(
            "https://discord.com/api/webhooks/000/xxx",
            title="OAuth 失効",
            message="invalid_grant",
            severity="error",
            action_hint="再認証を実行してください",
        )
        self.assertEqual(mode, "json")
        self.assertIn("[ERROR] OAuth 失効", payload["embeds"][0]["title"])
        self.assertEqual(payload["embeds"][0]["color"], na.SEVERITY_COLORS["error"])

        mode_s, payload_s, _ = na.build_alert_payload(
            "https://hooks.slack.com/services/T0/B0/XXX",
            title="API エラー",
            message="403 quotaExceeded",
            severity="warning",
        )
        self.assertEqual(mode_s, "json")
        self.assertIn("[WARNING] API エラー", payload_s["text"])

        mode_n, payload_n, headers_n = na.build_alert_payload(
            "https://ntfy.sh/sample-topic",
            title="定例エラー",
            message="timeout",
        )
        self.assertEqual(mode_n, "data")
        self.assertIsInstance(payload_n, bytes)
        self.assertEqual(headers_n["Priority"], "high")

    def test_sanitize_error_message_masks_webhook_tokens(self) -> None:
        """通信エラー時のログ文字列から Discord / Slack の Webhook トークンが確実にマスクされること。"""
        secret_discord = "https://discord.com/api/webhooks/1234567890/SECRET_TOKEN_XYZ"
        err = f"Max retries exceeded with url: /api/webhooks/1234567890/SECRET_TOKEN_XYZ ({secret_discord})"
        sanitized = na.sanitize_error_message(err, [secret_discord])
        self.assertNotIn("SECRET_TOKEN_XYZ", sanitized)
        self.assertIn("***", sanitized)

        secret_slack = "https://hooks.slack.com/services/T000/B000/SECRET_SLACK_TOKEN"
        sanitized_slack = na.sanitize_error_message(f"failed: {secret_slack}", [secret_slack])
        self.assertNotIn("SECRET_SLACK_TOKEN", sanitized_slack)

    def test_silent_health_checks_and_heartbeat_report(self) -> None:
        """サイレント疎通チェック（--check）と週次ハートビートレポート生成が OK/NG を正しく判定すること。"""
        class FakeResp:
            def __init__(self, status_code: int):
                self.status_code = status_code

        # Discord Webhook GET=200、フォーム URL GET=200 -> 全 OK（info）
        with patch.object(na.requests, "get", side_effect=[FakeResp(200), FakeResp(200)]):
            w_ok = na.check_webhook_health("https://discord.com/api/webhooks/111/secret")
            c_ok = na.check_contact_url_health("https://docs.google.com/forms/d/e/EXAMPLE/viewform")
        self.assertTrue(w_ok.ok)
        self.assertTrue(c_ok.ok)
        sev_ok, title_ok, msg_ok = na.build_heartbeat_report([w_ok, c_ok], ytdlp_version="2026.10.26")
        self.assertEqual(sev_ok, "info")
        self.assertIn("正常", title_ok)
        self.assertIn("2026.10.26", msg_ok)

        # Discord Webhook GET=404 -> NG（warning）
        with patch.object(na.requests, "get", return_value=FakeResp(404)):
            w_ng = na.check_webhook_health("https://discord.com/api/webhooks/111/deleted")
        self.assertFalse(w_ng.ok)
        sev_ng, title_ng, _ = na.build_heartbeat_report([w_ng, c_ok])
        self.assertEqual(sev_ng, "warning")
        self.assertIn("要確認", title_ng)


if __name__ == "__main__":
    unittest.main()
