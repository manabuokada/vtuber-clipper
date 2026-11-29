"""yt-dlp 実行パス解決および更新チェック・自動アップデート CLI（Issue #23）のユニットテスト。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import runtime as rt  # noqa: E402
from scripts.common import settings as st  # noqa: E402
from scripts.maintenance import check_updates as cu  # noqa: E402


class CheckUpdatesTest(unittest.TestCase):
    """yt-dlp 解決優先順位・バージョン比較・notify_only/auto_update の安全制御を検証する。"""

    def _base_settings(self, mode: str = "notify_only") -> dict:
        cfg = st.load_settings(Path("/nonexistent/settings.yaml"))
        cfg["maintenance"]["yt_dlp"]["mode"] = mode
        cfg["notifications"]["alert_webhook_url"] = "https://discord.com/api/webhooks/111/secret_token"
        return cfg

    def test_resolve_ytdlp_prefers_venv_then_falls_back_to_path(self) -> None:
        """プロジェクト .venv/bin/yt-dlp が存在する場合は優先され、無ければ PATH へフォールバックすること。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            fake_py = venv_bin / "python"
            fake_py.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_py.chmod(0o755)

            # 1) .venv 内に yt-dlp が無い場合は PATH 側のバイナリへフォールバックすること
            with patch.object(rt.shutil, "which", return_value="/usr/bin/yt-dlp"):
                resolved_sys = rt.resolve_ytdlp_executable(python_executable=fake_py, base_dir=root)
                self.assertEqual(resolved_sys, "/usr/bin/yt-dlp")
                self.assertFalse(rt.is_venv_managed_executable(resolved_sys, python_executable=fake_py, base_dir=root))

            # 2) .venv/bin/yt-dlp が存在する場合はそちらが優先され、venv 管理下と判定されること
            fake_ytdlp = venv_bin / "yt-dlp"
            fake_ytdlp.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_ytdlp.chmod(0o755)

            resolved_venv = rt.resolve_ytdlp_executable(python_executable=fake_py, base_dir=root)
            self.assertEqual(resolved_venv, str(fake_ytdlp))
            self.assertTrue(rt.is_venv_managed_executable(resolved_venv, python_executable=fake_py, base_dir=root))

    def test_version_comparison_handles_calver_numbers(self) -> None:
        """CalVer 形式（ゼロ埋め含む）のバージョン比較が数値順に正しく判定されること。"""
        self.assertTrue(cu.is_update_available("2026.10.26", "2026.11.01"))
        self.assertTrue(cu.is_update_available("2026.02.04", "2026.10.01"))
        self.assertFalse(cu.is_update_available("2026.11.01", "2026.11.01"))
        self.assertFalse(cu.is_update_available("2026.11.05", "2026.11.01"))

    def test_notify_only_mode_reports_update_without_running_pip(self) -> None:
        """notify_only モードでは更新検知と通知のみを行い、pip アップグレードは実行しないこと。"""
        cfg = self._base_settings(mode="notify_only")
        with (
            patch.object(cu, "get_installed_ytdlp_version", return_value="2026.10.26"),
            patch.object(cu, "fetch_latest_ytdlp_version", return_value="2026.11.29"),
            patch.object(cu, "run_ytdlp_pip_upgrade") as mock_upgrade,
            patch.object(cu, "send_alert", return_value=True) as mock_alert,
        ):
            res = cu.check_and_maybe_update_ytdlp(cfg, executable="/usr/bin/yt-dlp")

        self.assertEqual(res.status, "update_available")
        self.assertTrue(res.notified)
        mock_upgrade.assert_not_called()
        mock_alert.assert_called_once()
        self.assertEqual(mock_alert.call_args.kwargs["severity"], "info")

    def test_auto_update_skips_system_binary_and_warns(self) -> None:
        """auto_update モードでもシステムバイナリ（/usr/bin/yt-dlp）は自動上書きせず警告通知でスキップすること。"""
        cfg = self._base_settings(mode="auto_update")
        with (
            patch.object(cu, "is_venv_managed_executable", return_value=False),
            patch.object(cu, "get_installed_ytdlp_version", return_value="2026.10.26"),
            patch.object(cu, "fetch_latest_ytdlp_version", return_value="2026.11.29"),
            patch.object(cu, "run_ytdlp_pip_upgrade") as mock_upgrade,
            patch.object(cu, "send_alert", return_value=True) as mock_alert,
        ):
            res = cu.check_and_maybe_update_ytdlp(cfg, executable="/usr/bin/yt-dlp")

        self.assertEqual(res.status, "skipped_system_binary")
        self.assertTrue(res.notified)
        mock_upgrade.assert_not_called()
        mock_alert.assert_called_once()
        self.assertEqual(mock_alert.call_args.kwargs["severity"], "warning")

    def test_auto_update_upgrades_and_verifies_venv_ytdlp(self) -> None:
        """auto_update モードで venv 管理下の yt-dlp を更新し、更新後検証を通過して updated となること。"""
        cfg = self._base_settings(mode="auto_update")
        with (
            patch.object(cu, "is_venv_managed_executable", return_value=True),
            patch.object(cu, "get_installed_ytdlp_version", return_value="2026.10.26"),
            patch.object(cu, "fetch_latest_ytdlp_version", return_value="2026.11.29"),
            patch.object(cu, "run_ytdlp_pip_upgrade", return_value=(True, "Successfully installed")) as mock_upgrade,
            patch.object(cu, "verify_ytdlp_installation", return_value=(True, "2026.11.29")) as mock_verify,
            patch.object(cu, "send_alert", return_value=True) as mock_alert,
        ):
            res = cu.check_and_maybe_update_ytdlp(cfg, executable="/tmp/project/.venv/bin/yt-dlp")

        self.assertEqual(res.status, "updated")
        self.assertEqual(res.new_version, "2026.11.29")
        self.assertTrue(res.notified)
        mock_upgrade.assert_called_once()
        mock_verify.assert_called_once()
        mock_alert.assert_called_once()
        self.assertEqual(mock_alert.call_args.kwargs["severity"], "info")

    def test_auto_update_failure_sends_error_alert(self) -> None:
        """pip による自動更新が失敗した場合に update_failed を返し、トークン秘匿済みエラーアラートを送信すること。"""
        cfg = self._base_settings(mode="auto_update")
        with (
            patch.object(cu, "is_venv_managed_executable", return_value=True),
            patch.object(cu, "get_installed_ytdlp_version", return_value="2026.10.26"),
            patch.object(cu, "fetch_latest_ytdlp_version", return_value="2026.11.29"),
            patch.object(cu, "run_ytdlp_pip_upgrade", return_value=(False, "pip network error")),
            patch.object(cu, "send_alert", return_value=True) as mock_alert,
        ):
            res = cu.check_and_maybe_update_ytdlp(cfg, executable="/tmp/project/.venv/bin/yt-dlp")

        self.assertEqual(res.status, "update_failed")
        self.assertTrue(res.notified)
        mock_alert.assert_called_once()
        self.assertEqual(mock_alert.call_args.kwargs["severity"], "error")


if __name__ == "__main__":
    unittest.main()
