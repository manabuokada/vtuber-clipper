#!/usr/bin/env python3
"""
YouTube Data API v3 を使って切り抜き動画をアップロードするスクリプト（方法A）。

事前準備:
  1. Google Cloud Console でプロジェクトを作成し「YouTube Data API v3」を有効化
  2. OAuth 同意画面を設定し、テストユーザーに自分の Google アカウントを追加
  3. 認証情報 →「OAuth クライアント ID」（アプリケーションの種類: デスクトップ アプリ）を作成
  4. JSON をダウンロードし、`config/client_secret.json` として配置

使い方:
  ./.venv/bin/python scripts/publish/upload_youtube.py --video work/clips/<name>/edited_shorts.mp4 --meta work/clips/<name>/metadata.json
  # テスト確認のみ（アップロードせず設定と認証チェック）:
  ./.venv/bin/python scripts/publish/upload_youtube.py --video work/clips/<name>/edited_shorts.mp4 --meta work/clips/<name>/metadata.json --dry-run
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import shlex
import stat
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.settings import (  # noqa: E402
    DEFAULT_SETTINGS_PATH,
    load_settings,
    resolve_metadata_config,
    resolve_notification_urls,
)
from scripts.publish.metadata_utils import (  # noqa: E402
    find_channel_for_metadata,
    format_metadata_report,
    load_channels,
    prepare_and_validate_metadata,
)
from scripts.publish.notify_alert import detect_webhook_provider, sanitize_error_message, send_alert  # noqa: E402

CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "upload_config.json"
CHANNELS_PATH = CONFIG_DIR / "channels.yaml"


def check_channel_lock(
    youtube,
    lock_channel: bool = False,
    *,
    token_path: Path | None = None,
) -> tuple[str, str]:
    resp = youtube.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        print(
            "[エラー] この Google アカウントには YouTube チャンネルがまだ作成されていません。\n"
            "YouTube を開いて右上アイコンから「チャンネルを作成」を行ってから再実行してください。",
            file=sys.stderr,
        )
        sys.exit(1)
    ch_id = items[0]["id"]
    ch_title = items[0]["snippet"]["title"]

    if lock_channel:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
        cfg["allowed_channel_id"] = ch_id
        cfg["allowed_channel_title"] = ch_title
        CONFIG_PATH.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"投稿先チャンネルをロックしました: {ch_title} ({ch_id})")
        return ch_id, ch_title

    effective_token = token_path or (CONFIG_DIR / "token.json")
    token_arg = f" --token {shlex.quote(str(effective_token))}" if token_path is not None else ""
    lock_cmd = f"./.venv/bin/python scripts/publish/upload_youtube.py --auth-and-lock{token_arg}"

    if not CONFIG_PATH.exists():
        print(
            f"[誤爆防止停止] 投稿先チャンネルが未ロックです（{CONFIG_PATH} が存在しません）。\n"
            "誤チャンネルへのアップロードを防ぐため処理を中止しました。\n"
            "対処法: 初回は以下のコマンドで投稿先チャンネルをロックしてから再実行してください:\n"
            f"  {lock_cmd}",
            file=sys.stderr,
        )
        sys.exit(1)

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    allowed = str(cfg.get("allowed_channel_id") or "").strip()
    if not allowed:
        print(
            f"[誤爆防止停止] 投稿先チャンネルID（allowed_channel_id）が未設定です（{CONFIG_PATH}）。\n"
            "誤チャンネルへのアップロードを防ぐため処理を中止しました。\n"
            "対処法: 以下のコマンドで投稿先チャンネルをロックしてから再実行してください:\n"
            f"  {lock_cmd}",
            file=sys.stderr,
        )
        sys.exit(1)

    if allowed != ch_id:
        print(
            f"[誤爆防止停止] 認証チャンネル ({ch_title} / {ch_id}) が、"
            f"ロック済みチャンネル ({cfg.get('allowed_channel_title')} / {allowed}) と一致しません！\n"
            "対処法:\n"
            f"  - 別アカウントで認証してしまった場合: `{effective_token}` を削除し、正しいアカウントで再認証してください。\n"
            f"  - 投稿先チャンネルを変更したい場合: 意図したチャンネルであることを確認のうえ `{lock_cmd}` を再実行してください。",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"認証チャンネル確認OK: {ch_title} ({ch_id})")
    return ch_id, ch_title


def enforce_token_permissions(token_path: Path) -> None:
    """POSIX 環境で既存 token.json の権限が緩い場合に 0o600 へ補正する。"""
    if os.name != "posix" or not token_path.exists():
        return
    mode = stat.S_IMODE(token_path.stat().st_mode)
    if mode & 0o077:
        os.chmod(token_path, 0o600)


def save_token_secure(token_path: Path, content: str) -> None:
    """OAuth トークンを保存する。POSIX 環境では作成時から 0o600 に制限する。"""
    token_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        fd = os.open(
            str(token_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(content)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    else:
        token_path.write_text(content, encoding="utf-8")


def warn_if_permissive_secret(secret_path: Path) -> None:
    """POSIX 環境で client_secret.json の権限が緩い場合（group/other に権限あり）に警告する。"""
    if os.name != "posix" or not secret_path.exists():
        return
    mode = stat.S_IMODE(secret_path.stat().st_mode)
    if mode & 0o077:
        print(
            f"[Warning] {secret_path} のファイル権限が緩くなっています（現在: {oct(mode)}）。"
            f"`chmod 600 {secret_path}` で制限することを推奨します。",
            file=sys.stderr,
        )


def get_authenticated_service(client_secret_path: Path, token_path: Path):
    warn_if_permissive_secret(client_secret_path)
    creds = None
    if token_path.exists():
        enforce_token_permissions(token_path)
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not client_secret_path.exists():
                print(
                    f"[エラー] OAuth クライアントシークレットが見つかりません: {client_secret_path}\n"
                    "Google Cloud Console からデスクトップアプリ用の OAuth JSON をダウンロードし、"
                    f"`{client_secret_path}` に配置してください。",
                    file=sys.stderr,
                )
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(
                str(client_secret_path), SCOPES
            )
            creds = flow.run_local_server(port=0)

        save_token_secure(token_path, creds.to_json())

    return build("youtube", "v3", credentials=creds)


def parse_bool_flag(value, default: bool = False) -> bool:
    """真偽値フラグを安全に解釈する（文字列 'false' 等を誤って True にしない）。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off", ""):
            return False
    raise ValueError(f"真偽値として解釈できない値です: {value!r}")


def load_raw_metadata(meta_path: Path) -> dict:
    """metadata.json を安全に読み込み、型と必須キーを検証する。"""
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"メタデータ JSON の読み込みに失敗しました ({meta_path}): {e}") from e
    if not isinstance(raw, dict):
        raise ValueError(f"メタデータ JSON のトップレベルはオブジェクトである必要があります: {meta_path}")
    for required in ("title", "description"):
        val = raw.get(required)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"メタデータに必須文字列キー '{required}' が不足しています: {meta_path}")
    if "madeForKids" in raw:
        raw["madeForKids"] = parse_bool_flag(raw["madeForKids"], default=False)
    return raw


def get_upload_marker_path(video_path: Path) -> Path:
    """二重アップロード防止用のマーカーファイルパスを返す。"""
    return video_path.parent / f"{video_path.name}.uploaded.json"


def build_idempotency_key(
    video_path: Path,
    channel_id: str | None = None,
    explicit_key: str | None = None,
) -> str:
    """動画ファイルと投稿先チャンネルから冪等キーを生成する（#94 整合）。"""
    if explicit_key and str(explicit_key).strip():
        return str(explicit_key).strip()
    h = hashlib.sha256()
    with video_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()[:16]
    ch = (channel_id or "").strip()
    return f"{digest}:{ch}" if ch else digest


def get_upload_lock_path(video_path: Path) -> Path:
    """同一動画の同時アップロードを防ぐロックファイルパスを返す。"""
    return video_path.parent / f"{video_path.name}.upload.lock"


@contextmanager
def upload_file_lock(video_path: Path):
    """同一動画に対するプロセス間排他ロックを取得する。"""
    lock_path = get_upload_lock_path(video_path)
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise RuntimeError(
                f"同一動画のアップロードが別プロセスで実行中です: {video_path.name} ({lock_path.name})"
            ) from e
        yield
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


def read_upload_marker(marker_path: Path) -> dict | None:
    """アップロードマーカーを読み込む。completed（video_id あり）または pending を返す。"""
    if not marker_path.exists():
        return None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("video_id"), str) and data["video_id"].strip():
        return data
    if data.get("status") == "pending":
        return data
    return None


def write_upload_marker(
    marker_path: Path,
    *,
    video_id: str,
    idempotency_key: str,
    channel_id: str | None,
    video_path: Path,
    title: str,
    privacy: str,
    status: str = "completed",
) -> bool:
    """アップロードマーカー（pending / completed）を保存する。成功時 True、失敗時 False。"""
    payload = {
        "status": status,
        "video_id": video_id,
        "idempotency_key": idempotency_key,
        "channel_id": channel_id or "",
        "video_name": video_path.name,
        "title": title,
        "privacyStatus": privacy,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        marker_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError as e:
        print(f"[警告] アップロード済みマーカーの保存に失敗しました: {marker_path} ({e})", file=sys.stderr)
        return False


def upload_video(
    youtube,
    video_path: Path,
    meta: dict,
    thumbnail_path: Path | None,
    *,
    marker_path: Path | None = None,
    idempotency_key: str | None = None,
    channel_id: str | None = None,
):
    body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": str(meta.get("categoryId", "25")),  # 25 = News & Politics
            "defaultLanguage": meta.get("defaultLanguage", "ja"),
        },
        "status": {
            "privacyStatus": meta.get("privacyStatus", "private"),
            "selfDeclaredMadeForKids": parse_bool_flag(meta.get("madeForKids", False)),
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        chunksize=8 * 1024 * 1024,
        resumable=True,
    )

    request = youtube.videos().insert(
        part=",".join(body.keys()),
        body=body,
        media_body=media,
    )

    print(f"アップロード開始: {video_path.name}")
    print(f"タイトル: {body['snippet']['title']}")
    print(f"公開設定: {body['status']['privacyStatus']}")

    response = None
    while response is None:
        status, response = request.next_chunk(num_retries=5)
        if status:
            print(f"  進捗: {int(status.progress() * 100)}%")

    video_id = response["id"]
    print(f"\nアップロード完了! Video ID: {video_id}")
    print(f"YouTube Studio: https://studio.youtube.com/video/{video_id}/edit")
    print(f"視聴URL: https://www.youtube.com/watch?v={video_id}")

    if marker_path is not None:
        write_upload_marker(
            marker_path,
            video_id=video_id,
            idempotency_key=idempotency_key or "",
            channel_id=channel_id,
            video_path=video_path,
            title=body["snippet"]["title"],
            privacy=body["status"]["privacyStatus"],
        )

    if thumbnail_path and thumbnail_path.exists():
        print(f"サムネイルを設定中: {thumbnail_path.name}")
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
            ).execute()
            print("サムネイル設定完了!")
        except Exception as e:
            print(f"[注意] サムネイル設定をスキップしました（Shorts仕様・通信エラー等の可能性）: {e}")

    return video_id


def resolve_notify_url(
    cli_url: str | None,
    settings: dict | None = None,
) -> str | None:
    resolved = resolve_notification_urls(
        settings or {},
        legacy_upload_config_path=CONFIG_PATH,
        cli_notify_url=cli_url,
    )
    return resolved["notify_webhook_url"]


def resolve_alert_url(
    cli_alert_url: str | None = None,
    cli_notify_url: str | None = None,
    settings: dict | None = None,
) -> str | None:
    resolved = resolve_notification_urls(
        settings or {},
        legacy_upload_config_path=CONFIG_PATH,
        cli_notify_url=cli_notify_url,
        cli_alert_url=cli_alert_url,
    )
    return resolved["alert_webhook_url"]


def send_webhook_notification(
    webhook_url: str,
    channel_title: str,
    video_title: str,
    video_id: str,
    privacy: str,
) -> bool:
    studio_url = f"https://studio.youtube.com/video/{video_id}/edit"
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    host = (urlparse(webhook_url).hostname or "").lower()
    provider = detect_webhook_provider(webhook_url)

    try:
        if provider == "discord":
            payload = {
                "embeds": [
                    {
                        "title": "YouTube アップロード完了",
                        "description": f"**{video_title}**",
                        "color": 0x5865F2,
                        "fields": [
                            {"name": "チャンネル", "value": channel_title, "inline": True},
                            {"name": "公開設定", "value": privacy, "inline": True},
                            {"name": "YouTube Studio（確認・公開）", "value": studio_url, "inline": False},
                            {"name": "視聴URL", "value": watch_url, "inline": False},
                        ],
                    }
                ]
            }
            resp = requests.post(webhook_url, json=payload, timeout=15)
        elif provider == "slack":
            text = (
                f"*YouTube アップロード完了* ({channel_title})\n"
                f"• タイトル: {video_title}\n"
                f"• 公開設定: `{privacy}`\n"
                f"• Studio: {studio_url}\n"
                f"• 視聴URL: {watch_url}"
            )
            resp = requests.post(webhook_url, json={"text": text}, timeout=15)
        elif provider == "ntfy":
            body = f"[{channel_title}] ({privacy})\n{video_title}\n{studio_url}"
            resp = requests.post(
                webhook_url,
                data=body.encode("utf-8"),
                headers={
                    "Title": "YouTube Upload Complete",
                    "Click": studio_url,
                    "Tags": "clapper",
                },
                timeout=15,
            )
        else:
            payload = {
                "event": "youtube_upload_complete",
                "channel": channel_title,
                "title": video_title,
                "video_id": video_id,
                "privacy": privacy,
                "studio_url": studio_url,
                "watch_url": watch_url,
            }
            resp = requests.post(webhook_url, json=payload, timeout=15)

        if 200 <= resp.status_code < 300:
            print(f"通知送信完了 ({host})")
            return True
        safe_body = sanitize_error_message(resp.text[:200], [webhook_url])
        print(f"[注意] 通知送信が失敗しました (HTTP {resp.status_code}): {safe_body}", file=sys.stderr)
        return False
    except Exception as e:
        safe_err = sanitize_error_message(e, [webhook_url])
        print(f"[注意] 通知送信中にエラーが発生しました: {safe_err}", file=sys.stderr)
        return False


def cleanup_uploaded_video(video_path: Path) -> bool:
    if not video_path.exists():
        return False
    try:
        size_mb = video_path.stat().st_size / (1024 * 1024)
        video_path.unlink()
        print(f"ローカル動画ファイルを削除しました: {video_path.name} ({size_mb:.2f} MB)")
        return True
    except OSError as e:
        print(f"[注意] ローカル動画ファイルの削除に失敗しました: {video_path} ({e})", file=sys.stderr)
        return False


def main():
    parser = argparse.ArgumentParser(description="YouTube Data API v3 動画アップローダー")
    parser.add_argument("--video", type=Path, default=BASE_DIR / "edited_clip.mp4")
    parser.add_argument("--meta", type=Path, default=BASE_DIR / "metadata.json")
    parser.add_argument("--thumbnail", type=Path, default=BASE_DIR / "thumbnail.jpg")
    parser.add_argument(
        "--client-secret", type=Path, default=CONFIG_DIR / "client_secret.json"
    )
    parser.add_argument("--token", type=Path, default=CONFIG_DIR / "token.json")
    parser.add_argument(
        "--privacy",
        choices=["private", "unlisted", "public"],
        default=None,
        help="metadata.json の privacyStatus を上書き",
    )
    parser.add_argument("--dry-run", action="store_true", help="アップロードせず内容確認のみ")
    parser.add_argument("--force", action="store_true", help="アップロード済みマーカーが存在しても強制再アップロードする")
    parser.add_argument("--cleanup", action="store_true", help="アップロード成功後にローカル動画ファイル（--video）を削除")
    parser.add_argument("--auth-and-lock", action="store_true", help="初回認証して投稿先チャンネルIDをロックするだけ")
    parser.add_argument("--notify-url", default=None, help="完了通知先 Webhook URL（Discord / Slack / ntfy.sh 自動判別）")
    parser.add_argument("--alert-url", default=None, help="異常アラート先 Webhook URL（未設定時は settings.yaml / notify_url へフォールバック）")
    parser.add_argument("--no-notify", action="store_true", help="完了通知・異常アラート送信をスキップ")
    parser.add_argument("--test-notify", action="store_true", help="アップロードせず Webhook 通知テストのみ実行")
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help="全体設定ファイル（デフォルト: config/settings.yaml）",
    )
    parser.add_argument(
        "--channels",
        type=Path,
        default=CHANNELS_PATH,
        help="承認済みチャンネル定義ファイル（デフォルト: config/channels.yaml）",
    )
    parser.add_argument("--channel", default=None, help="元配信チャンネルの明示指定（channel_id / handle / name）")
    args = parser.parse_args()

    settings = load_settings(args.settings)

    if args.test_notify:
        url = resolve_notify_url(args.notify_url, settings=settings)
        if not url:
            print(
                "[エラー] 通知先 Webhook URL が未設定です。\n"
                "--notify-url / 環境変数 NOTIFY_WEBHOOK_URL / settings.yaml / upload_config.json のいずれかを設定してください。",
                file=sys.stderr,
            )
            sys.exit(1)
        ok = send_webhook_notification(
            url,
            channel_title="テストチャンネル",
            video_title="Webhook 通知テスト動画 #Shorts",
            video_id="dQw4w9WgXcQ",
            privacy="private",
        )
        sys.exit(0 if ok else 1)

    if args.auth_and_lock:
        youtube = get_authenticated_service(args.client_secret, args.token)
        os.chmod(args.token, 0o600)
        check_channel_lock(youtube, lock_channel=True, token_path=args.token)
        return

    if not args.video.exists():
        print(f"[エラー] 動画ファイルが見つかりません: {args.video}", file=sys.stderr)
        sys.exit(1)
    if not args.meta.exists():
        print(f"[エラー] メタデータファイルが見つかりません: {args.meta}", file=sys.stderr)
        sys.exit(1)

    try:
        raw_meta = load_raw_metadata(args.meta)
    except ValueError as e:
        print(f"[エラー] {e}", file=sys.stderr)
        sys.exit(1)
    if args.privacy:
        raw_meta["privacyStatus"] = args.privacy

    mcfg = resolve_metadata_config(settings)
    channels = load_channels(args.channels)
    matched_channel = find_channel_for_metadata(raw_meta, channels, channel_hint=args.channel)
    meta_result = prepare_and_validate_metadata(
        raw_meta,
        settings=settings,
        channel=matched_channel,
    )
    meta = meta_result.meta
    report = format_metadata_report(meta_result, max_tags_chars=mcfg["max_tags_total_chars"])
    notify_url = resolve_notify_url(args.notify_url, settings=settings)
    alert_url = resolve_alert_url(args.alert_url, args.notify_url, settings=settings)

    if args.dry_run:
        print("=== DRY RUN ===")
        print(f"Video     : {args.video} ({args.video.stat().st_size / (1024*1024):.2f} MB)")
        print(f"Thumbnail : {args.thumbnail if args.thumbnail.exists() else '(なし)'}")
        lock_status = "未設定（実アップロード前に --auth-and-lock が必要）"
        if CONFIG_PATH.exists():
            try:
                lock_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                allowed_id = str(lock_cfg.get("allowed_channel_id") or "").strip()
                if allowed_id:
                    allowed_title = lock_cfg.get("allowed_channel_title") or ""
                    lock_status = f"OK ({allowed_title} / {allowed_id})" if allowed_title else f"OK ({allowed_id})"
            except Exception:
                lock_status = f"読込エラー ({CONFIG_PATH})"
        print(f"Secret    : {'OK' if args.client_secret.exists() else '未配置 (' + str(args.client_secret) + ')'}")
        print(f"Lock      : {lock_status}")
        print(f"Notify    : {'OFF (--no-notify)' if args.no_notify else ('設定あり' if notify_url else '未設定')}")
        print(f"Alert     : {'OFF (--no-notify)' if args.no_notify else ('設定あり' if alert_url else '未設定')}")
        print(f"Cleanup   : {'ON (--cleanup)' if args.cleanup else 'OFF'}")
        print(report)
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        if meta_result.errors:
            sys.exit(1)
        return

    print(report)
    if meta_result.errors:
        print("[エラー] メタデータ検証に失敗したためアップロードを中止しました。", file=sys.stderr)
        sys.exit(1)

    try:
        youtube = get_authenticated_service(args.client_secret, args.token)
    except Exception as e:
        print(f"[OAuth 認証エラー] {e}", file=sys.stderr)
        if not args.no_notify and alert_url:
            send_alert(
                alert_url,
                title="YouTube OAuth 認証エラー",
                message=f"YouTube API の認証またはトークン更新に失敗しました: {e}",
                severity="error",
                action_hint="upload_youtube.py --auth-and-lock を実行して再認証してください（docs/incident_runbook.md 参照）。",
                source="upload_youtube.py",
            )
        sys.exit(1)

    os.chmod(args.token, 0o600)
    ch_id, ch_title = check_channel_lock(youtube, lock_channel=False, token_path=args.token)
    marker_path = get_upload_marker_path(args.video)
    idempotency_key = build_idempotency_key(
        args.video,
        channel_id=ch_id,
        explicit_key=meta.get("idempotency_key"),
    )

    try:
        lock_ctx = upload_file_lock(args.video)
    except OSError as e:
        print(f"[エラー] アップロード用ロックファイルを開けません: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        with lock_ctx:
            if not args.video.exists():
                print(f"[エラー] 動画ファイルが見つかりません: {args.video}", file=sys.stderr)
                sys.exit(1)

            existing_marker = read_upload_marker(marker_path)
            if existing_marker and not args.force:
                if existing_marker.get("status") == "pending" and not existing_marker.get("video_id"):
                    print(
                        f"[エラー] 未完了のアップロードマーカーが存在するため自動再送を中止しました ({marker_path.name})。\n"
                        "  YouTube Studio で重複がないか確認のうえ、再実行する場合は --force を指定してください。",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                print(
                    f"[スキップ] アップロード済みマーカーが存在するため再アップロードを中止しました: "
                    f"Video ID={existing_marker['video_id']} ({marker_path.name})\n"
                    "  再アップロードする場合は --force を指定してください。"
                )
                return

            # 送信前に保留（pending）状態を永続記録し、書き込み不可時の重複リスクを防止
            if not write_upload_marker(
                marker_path,
                video_id="",
                idempotency_key=idempotency_key,
                channel_id=ch_id,
                video_path=args.video,
                title=meta["title"],
                privacy=meta.get("privacyStatus", "private"),
                status="pending",
            ):
                print(
                    f"[エラー] 送信前の保留マーカーを保存できないためアップロードを中止しました: {marker_path}",
                    file=sys.stderr,
                )
                sys.exit(1)

            try:
                video_id = upload_video(
                    youtube,
                    args.video,
                    meta,
                    args.thumbnail if args.thumbnail.exists() else None,
                    marker_path=marker_path,
                    idempotency_key=idempotency_key,
                    channel_id=ch_id,
                )
            except Exception as e:
                err_kind = "YouTube API エラー" if isinstance(e, HttpError) else "アップロードエラー"
                print(f"[{err_kind}] {e}", file=sys.stderr)
                if not args.no_notify and alert_url:
                    send_alert(
                        alert_url,
                        title=f"YouTube {err_kind}",
                        message=f"動画アップロードに失敗しました ({meta.get('title', '')}): {e}",
                        severity="error",
                        action_hint="YouTube Studio で未投稿を確認した場合のみ --force で再実行してください（docs/incident_runbook.md 参照）。",
                        source="upload_youtube.py",
                    )
                sys.exit(1)

            saved_marker = read_upload_marker(marker_path)
            marker_verified = bool(
                saved_marker
                and saved_marker.get("video_id") == video_id
                and saved_marker.get("idempotency_key") == idempotency_key
            )
            if not marker_verified:
                print(
                    f"[エラー] 動画はアップロード済み（Video ID={video_id}）ですが、完了マーカーの保存検証に失敗しました。"
                    "重複防止のため自動再送は停止されます。YouTube Studio を確認してください。",
                    file=sys.stderr,
                )

            if args.cleanup:
                if marker_verified:
                    cleanup_uploaded_video(args.video)
                else:
                    print(
                        f"[警告] アップロード済みマーカーの検証に失敗したため --cleanup をスキップしました: {args.video.name}",
                        file=sys.stderr,
                    )
    except RuntimeError as e:
        print(f"[エラー] {e}", file=sys.stderr)
        sys.exit(1)

    if not args.no_notify and notify_url:
        send_webhook_notification(
            notify_url,
            channel_title=ch_title,
            video_title=meta["title"],
            video_id=video_id,
            privacy=meta.get("privacyStatus", "private"),
        )

    if not marker_verified:
        sys.exit(1)


if __name__ == "__main__":
    main()
