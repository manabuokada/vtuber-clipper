#!/usr/bin/env python3
"""
yt-dlp のバージョン更新チェック・自動アップデート・更新後検証を行うメンテナンス CLI。

使い方:
  # 更新チェック（settings.yaml の maintenance.yt_dlp.mode に従う。デフォルト: notify_only）
  ./.venv/bin/python scripts/maintenance/check_updates.py
  # 明示的に通知のみモードでドライラン確認
  ./.venv/bin/python scripts/maintenance/check_updates.py --mode notify_only --dry-run
  # .venv 管理下の yt-dlp を自動更新＋更新後検証
  ./.venv/bin/python scripts/maintenance/check_updates.py --mode auto_update
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.runtime import is_venv_managed_executable, resolve_ytdlp_executable  # noqa: E402
from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    LEGACY_UPLOAD_CONFIG_PATH,
    load_settings,
    resolve_maintenance_config,
    resolve_notification_urls,
)
from scripts.publish.notify_alert import sanitize_error_message, send_alert  # noqa: E402

PYPI_YTDLP_URL = "https://pypi.org/pypi/yt-dlp/json"


@dataclass
class UpdateCheckResult:
    """yt-dlp 更新チェック／自動更新の実行結果。"""

    status: str  # up_to_date | update_available | updated | skipped_system_binary | check_failed | update_failed | verify_failed
    executable: str
    venv_managed: bool
    mode: str
    current_version: str
    latest_version: str
    new_version: str = ""
    notified: bool = False
    message: str = ""


def parse_version_tuple(version: str) -> tuple[int, ...]:
    """ドット区切りのバージョン文字列（例: 2026.02.04 / 2026.10.26）を数値タプルへ変換する。"""
    nums = [int(part) for part in re.findall(r"\d+", str(version or ""))]
    return tuple(nums)


def is_update_available(current_version: str, latest_version: str) -> bool:
    """現在バージョンより最新バージョンが新しいか判定する。"""
    cur = parse_version_tuple(current_version)
    lat = parse_version_tuple(latest_version)
    if not cur or not lat:
        return False
    return lat > cur


def get_installed_ytdlp_version(executable: str, *, timeout: int = 10) -> str:
    """指定された yt-dlp 実行ファイルのバージョンを取得する（失敗時は empty string）。"""
    try:
        proc = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return ""


def fetch_latest_ytdlp_version(*, timeout: int = 10, url: str = PYPI_YTDLP_URL) -> str:
    """PyPI JSON API から yt-dlp の最新バージョンを取得する。"""
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return str(((data or {}).get("info") or {}).get("version") or "").strip()


def run_ytdlp_pip_upgrade(python_executable: str | None = None, *, timeout: int = 180) -> tuple[bool, str]:
    """実行中仮想環境の pip を使って yt-dlp をアップグレードする。"""
    py = python_executable or sys.executable
    cmd = [py, "-m", "pip", "install", "--upgrade", "yt-dlp"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, detail
    except Exception as e:
        return False, str(e)


def verify_ytdlp_installation(executable: str, *, timeout: int = 15) -> tuple[bool, str]:
    """更新後の yt-dlp が正常に起動しバージョン出力と --help が成功するか検証する。"""
    ver = get_installed_ytdlp_version(executable, timeout=timeout)
    if not ver:
        return False, "yt-dlp --version の取得に失敗しました"
    try:
        proc = subprocess.run([executable, "--help"], capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            return False, f"yt-dlp --help が異常終了しました (exit {proc.returncode})"
    except Exception as e:
        return False, f"yt-dlp --help 実行エラー: {e}"
    return True, ver


def _maybe_notify(
    alert_url: str | None,
    *,
    enabled: bool,
    dry_run: bool,
    title: str,
    message: str,
    severity: str,
    action_hint: str = "",
) -> bool:
    if not enabled or not alert_url or dry_run:
        return False
    return send_alert(
        alert_url,
        title=title,
        message=message,
        severity=severity,
        action_hint=action_hint,
        source="check_updates.py",
    )


def check_and_maybe_update_ytdlp(
    settings: dict[str, Any],
    *,
    cli_mode: str | None = None,
    cli_alert_url: str | None = None,
    no_notify: bool = False,
    dry_run: bool = False,
    executable: str | None = None,
    python_executable: Path | None = None,
    timeout: int = 10,
) -> UpdateCheckResult:
    """yt-dlp の最新バージョンを確認し、設定モードに応じて通知または安全に自動更新を実行する。"""
    mcfg = resolve_maintenance_config(settings, mode=cli_mode)
    mode = mcfg["mode"]
    notify_enabled = mcfg["notify_on_update"] and not no_notify
    verify_after = mcfg["verify_after_update"]

    urls = resolve_notification_urls(
        settings,
        legacy_upload_config_path=LEGACY_UPLOAD_CONFIG_PATH,
        cli_alert_url=cli_alert_url,
    )
    alert_url = urls["alert_webhook_url"]

    exe = executable or resolve_ytdlp_executable(python_executable=python_executable)
    venv_managed = is_venv_managed_executable(exe, python_executable=python_executable)
    current = get_installed_ytdlp_version(exe, timeout=timeout)

    if not current:
        msg = f"yt-dlp の現行バージョンを取得できませんでした（実行パス: {exe}）"
        notified = _maybe_notify(
            alert_url,
            enabled=not no_notify,
            dry_run=dry_run,
            title="yt-dlp バージョン取得失敗",
            message=msg,
            severity="error",
            action_hint=".venv に yt-dlp をインストールするか PATH 上の実行ファイルを確認してください。",
        )
        return UpdateCheckResult(
            status="check_failed",
            executable=exe,
            venv_managed=venv_managed,
            mode=mode,
            current_version="",
            latest_version="",
            notified=notified,
            message=msg,
        )

    try:
        latest = fetch_latest_ytdlp_version(timeout=timeout)
    except Exception as e:
        safe_err = sanitize_error_message(e, [alert_url])
        msg = f"PyPI から yt-dlp 最新バージョンの取得に失敗しました: {safe_err}"
        notified = _maybe_notify(
            alert_url,
            enabled=not no_notify,
            dry_run=dry_run,
            title="yt-dlp 更新チェック失敗",
            message=msg,
            severity="warning",
            action_hint="ネットワーク接続または PyPI の稼働状況を確認してください。",
        )
        return UpdateCheckResult(
            status="check_failed",
            executable=exe,
            venv_managed=venv_managed,
            mode=mode,
            current_version=current,
            latest_version="",
            notified=notified,
            message=msg,
        )

    if not is_update_available(current, latest):
        return UpdateCheckResult(
            status="up_to_date",
            executable=exe,
            venv_managed=venv_managed,
            mode=mode,
            current_version=current,
            latest_version=latest,
            message=f"yt-dlp は最新です ({current})",
        )

    if mode != "auto_update":
        msg = f"yt-dlp の新バージョンが利用可能です: {current} -> {latest}（実行パス: {exe}）"
        notified = _maybe_notify(
            alert_url,
            enabled=notify_enabled,
            dry_run=dry_run,
            title="yt-dlp 更新あり（通知モード）",
            message=msg,
            severity="info",
            action_hint="仮想環境の場合は `pip install -U yt-dlp`、OS パッケージの場合はシステム更新を行ってください。",
        )
        return UpdateCheckResult(
            status="update_available",
            executable=exe,
            venv_managed=venv_managed,
            mode=mode,
            current_version=current,
            latest_version=latest,
            notified=notified,
            message=msg,
        )

    # auto_update モード: システムバイナリの無断上書きは禁止し警告に留める
    if not venv_managed:
        msg = (
            f"yt-dlp 更新を検知しましたが ({current} -> {latest})、実行パス ({exe}) が仮想環境外のため"
            "自動上書きをスキップしました。"
        )
        notified = _maybe_notify(
            alert_url,
            enabled=not no_notify,
            dry_run=dry_run,
            title="yt-dlp 自動更新スキップ（システムバイナリ）",
            message=msg,
            severity="warning",
            action_hint="OS パッケージを更新するか、`.venv` へ `pip install -r requirements.txt` で yt-dlp を導入してください。",
        )
        return UpdateCheckResult(
            status="skipped_system_binary",
            executable=exe,
            venv_managed=False,
            mode=mode,
            current_version=current,
            latest_version=latest,
            notified=notified,
            message=msg,
        )

    if dry_run:
        return UpdateCheckResult(
            status="update_available",
            executable=exe,
            venv_managed=True,
            mode=mode,
            current_version=current,
            latest_version=latest,
            message=f"[DRY-RUN] yt-dlp を自動更新します: {current} -> {latest}",
        )

    ok, detail = run_ytdlp_pip_upgrade(str(python_executable) if python_executable else None)
    if not ok:
        safe_detail = sanitize_error_message(detail[:500], [alert_url])
        msg = f"yt-dlp の自動更新に失敗しました ({current} -> {latest}): {safe_detail}"
        notified = _maybe_notify(
            alert_url,
            enabled=not no_notify,
            dry_run=False,
            title="yt-dlp 自動更新失敗",
            message=msg,
            severity="error",
            action_hint="仮想環境の pip 状態とネットワークを確認し、手動で `pip install -U yt-dlp` を確認してください。",
        )
        return UpdateCheckResult(
            status="update_failed",
            executable=exe,
            venv_managed=True,
            mode=mode,
            current_version=current,
            latest_version=latest,
            notified=notified,
            message=msg,
        )

    if verify_after:
        v_ok, v_info = verify_ytdlp_installation(exe, timeout=timeout)
        if not v_ok:
            msg = f"yt-dlp 更新後の動作確認に失敗しました ({current} -> {latest}): {v_info}"
            notified = _maybe_notify(
                alert_url,
                enabled=not no_notify,
                dry_run=False,
                title="yt-dlp 更新後検証失敗",
                message=msg,
                severity="error",
                action_hint=f"必要に応じて `pip install yt-dlp=={current}` でロールバックしてください。",
            )
            return UpdateCheckResult(
                status="verify_failed",
                executable=exe,
                venv_managed=True,
                mode=mode,
                current_version=current,
                latest_version=latest,
                notified=notified,
                message=msg,
            )
        new_ver = v_info
    else:
        new_ver = get_installed_ytdlp_version(exe, timeout=timeout) or latest

    msg = f"yt-dlp を自動更新しました: {current} -> {new_ver}"
    notified = _maybe_notify(
        alert_url,
        enabled=notify_enabled,
        dry_run=False,
        title="yt-dlp 自動更新完了",
        message=msg,
        severity="info",
    )
    return UpdateCheckResult(
        status="updated",
        executable=exe,
        venv_managed=True,
        mode=mode,
        current_version=current,
        latest_version=latest,
        new_version=new_ver,
        notified=notified,
        message=msg,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="yt-dlp バージョン更新チェック・自動アップデート CLI")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument(
        "--mode",
        choices=["notify_only", "auto_update"],
        default=None,
        help="更新モードの上書き（未指定時は settings.yaml の maintenance.yt_dlp.mode を参照）",
    )
    parser.add_argument("--alert-url", default=None, help="通知先 Webhook URL（未指定時は settings.yaml から解決）")
    parser.add_argument("--no-notify", action="store_true", help="Webhook 通知を送信しない")
    parser.add_argument("--dry-run", action="store_true", help="更新・通知を実行せず確認結果のみ表示")
    parser.add_argument("--json", action="store_true", help="結果を JSON 形式で出力")
    args = parser.parse_args()

    settings = load_settings(args.settings)
    result = check_and_maybe_update_ytdlp(
        settings,
        cli_mode=args.mode,
        cli_alert_url=args.alert_url,
        no_notify=args.no_notify,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print(f"=== yt-dlp 更新チェック ({result.status}) ===")
        print(f"実行パス   : {result.executable} ({'venv管理' if result.venv_managed else '外部/システム'})")
        print(f"モード     : {result.mode}")
        print(f"現行版     : {result.current_version or '(取得失敗)'}")
        print(f"最新版     : {result.latest_version or '(取得失敗)'}")
        if result.new_version:
            print(f"更新後     : {result.new_version}")
        print(f"結果       : {result.message}")

    return 1 if result.status in {"check_failed", "update_failed", "verify_failed"} else 0


if __name__ == "__main__":
    sys.exit(main())
