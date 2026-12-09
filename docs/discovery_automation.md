# 新人候補探索の 2 段階自動化と共有データハブ運用ガイド

本ドキュメントでは、新人 VTuber 候補の探索を **Stage 1（外部ディレクトリ＋YouTube Data API v3）** と **Stage 2（最終候補のみの `yt-dlp` 精査）** に分離し、**データ専用 Private リポジトリ** を共有ハブとして GitHub Actions とローカル環境で連携する運用手順をまとめます。

---

## 1. アーキテクチャ概要

```text
[GitHub Actions（Public リポ / 毎日自動実行）]
  └─ Stage 1: discover_candidates.py --source vtuberdiscovery --quiet --notify
       ├─ 外部新人ディレクトリ（vtuberdiscovery.com 等）からチャンネル ID 取得
       ├─ YouTube Data API v3 で一括取得（待機所・配信中含む、数秒・失敗ゼロ）
       ├─ 新規候補をデータ専用 Private リポの candidates.yaml へ自動追記・push
       └─ 新規ヒット時のみ Discord Webhook へ詳細通知（標準出力は件数のみ）

[ローカル PC（人間確認・切り抜き制作）]
  ├─ データ専用 Private リポを git pull
  ├─ Stage 2: enrich_candidates.py --data-dir <data_hub>（yt-dlp で字幕・チャット有無補完）
  ├─ 競合チェック（check_clip_saturation.py）＆ 証跡保全（capture_evidence.py）
  └─ 人間がガイドライン全文確認のうえ承認（自動承認禁止）
```

---

## 2. GitHub Actions（Public リポ）のセットアップ手順

### 2.1 データ専用 Private リポジトリの作成
1. GitHub で実運用データ保管用の **Private リポジトリ**（例: `<owner>/vtuber-clipper-data`）を作成します。
2. リポジトリ直下に空の `channels.yaml` / `candidates.yaml`（または既存ファイルをコピー）を配置します。
3. この Private リポジトリのみにアクセスできる **Fine-grained Personal Access Token**（`Contents: Read and write` のみ）を発行します。

### 2.2 GitHub Secrets の登録（本 Public リポジトリ側）
`Settings → Secrets and variables → Actions` に以下を登録します。

| Secret 名 | 必須 | 内容 |
|---|---|---|
| `YOUTUBE_API_KEY` | 必須 | Google Cloud で発行した YouTube Data API v3 の読み取り用 API キー |
| `DATA_REPO` | 推奨 | データ専用 Private リポジトリ（`owner/repo` 形式） |
| `DATA_REPO_TOKEN` | 推奨 | 上記 Private リポジトリ用の Fine-grained PAT（`Contents: Read and write`） |
| `NOTIFY_WEBHOOK_URL` | 推奨 | 新規候補発見時の Discord Webhook URL |
| `ALERT_WEBHOOK_URL` | 任意 | 異常・エラー通知先 Webhook URL（未設定時は `NOTIFY_WEBHOOK_URL` へフォールバック） |

> **秘匿対策**: ワークフローは `--quiet` オプション付きで実行されるため、Public リポジトリの Actions ログには件数・ステータスのみが出力され、配信者名・URL・概要欄等の固有名詞は一切出力されません。

---

## 3. ローカル実行コマンド例

### Stage 1（ローカルから手動実行する場合）
```bash
# ローカル config/ を使用（YOUTUBE_API_KEY または config/token.json を自動利用）
./.venv/bin/python scripts/discovery/discover_candidates.py \
  --source vtuberdiscovery --max-subs 500 --notify

# 共有データハブリポジトリを指定する場合
./.venv/bin/python scripts/discovery/discover_candidates.py \
  --source vtuberdiscovery --data-dir ../vtuber-clipper-data --max-subs 500
```

### Stage 2（最終候補の字幕・チャット有無を `yt-dlp` で補完）
```bash
./.venv/bin/python scripts/discovery/enrich_candidates.py
# 共有データハブ指定時
./.venv/bin/python scripts/discovery/enrich_candidates.py --data-dir ../vtuber-clipper-data
```

---

## 4. Linux `cron` でのローカル定例処理例（任意）

ローカル環境でのみ完結する定例処理（一時ファイル掃除・ローカル `.venv` の `yt-dlp` 更新チェック・死活監視）は、Linux の `crontab -e` に登録すると LLM を介さずゼロコストで自動運用できます。

```cron
# 毎週日曜 08:00 JST: yt-dlp 更新チェック＋Webhook 死活確認
0 8 * * 0 cd /path/to/vtuber_clipper && ./.venv/bin/python scripts/maintenance/check_updates.py && ./.venv/bin/python scripts/publish/notify_alert.py --heartbeat

# 毎日 04:00 JST: 古いローカル作業ファイルの掃除（必要に応じて）
0 4 * * * cd /path/to/vtuber_clipper && ./.venv/bin/python scripts/maintenance/cleanup_work.py --older-than 7 --apply --yes
```
