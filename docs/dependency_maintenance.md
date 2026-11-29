# 依存パッケージおよび `yt-dlp` のメンテナンス運用ガイド

YouTube 側の仕様変更（フォーマット・字幕・チャット抽出仕様など）に追従し、定例バッチの停止を防ぐための依存管理・更新手順です。

---

## 1. リポジトリ側の自動更新（Dependabot）

`.github/dependabot.yml` により、毎週月曜 09:00（JST）に以下の依存更新 PR が自動作成されます。

- `pip`: `requirements.txt` / `requirements-dev.txt`
- `github-actions`: `.github/workflows/`

更新 PR が作成されると GitHub Actions CI（`#2`）が自動実行されるため、テスト通過を確認したうえでマージしてください。

---

## 2. `yt-dlp` の管理方式とフォールバック

各スクリプトは `scripts/common/runtime.py` の `resolve_ytdlp_executable()` を通じて以下の優先順位で `yt-dlp` を解決します。

1. プロジェクト仮想環境（`.venv/bin/yt-dlp` または実行中 Python と同じ `bin/` 配下）
2. 環境変数 `PATH` 上の `yt-dlp`（OS パッケージ `/usr/bin/yt-dlp` 等へのフォールバック）

`.venv` 管理へ寄せる場合は、仮想環境上で `requirements.txt` をインストールします。

```bash
./.venv/bin/python -m pip install -r requirements.txt
```

---

## 3. 更新チェック・自動アップデート CLI

`scripts/maintenance/check_updates.py` を使って、`yt-dlp` の最新バージョン確認・通知・自動更新を行えます。

### 設定（`config/settings.yaml`）

```yaml
maintenance:
  yt_dlp:
    # notify_only: 更新検知と通知のみ（デフォルト・安全側）
    # auto_update: .venv 管理下の yt-dlp を自動更新し、更新後に --version / --help を検証
    mode: notify_only
    notify_on_update: true
    verify_after_update: true
```

### 実行例

```bash
# 設定に従ってチェック（デフォルトは通知のみ）
./.venv/bin/python scripts/maintenance/check_updates.py

# ドライランで確認のみ（更新・通知を行わない）
./.venv/bin/python scripts/maintenance/check_updates.py --dry-run

# .venv 管理下の yt-dlp を自動更新＋更新後検証
./.venv/bin/python scripts/maintenance/check_updates.py --mode auto_update
```

### 安全ガードレール
- **システムバイナリ保護**: 解決された `yt-dlp` が仮想環境外（例: `/usr/bin/yt-dlp`）の場合、`auto_update` モードでもパッケージマネージャ競合を避けるため自動上書きせず警告通知に留めます。
- **更新後検証と異常通知**: 自動更新に失敗した場合、または更新後の `--version` / `--help` 検証に失敗した場合は `notify_alert.py` 経由で異常アラートを送信し、終了コード `1` を返します。必要に応じて以下のコマンドで直前バージョンへロールバックしてください。

```bash
./.venv/bin/python -m pip install "yt-dlp==<直前のバージョン>"
```
