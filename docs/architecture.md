# アーキテクチャ（管理画面・データ・ジョブ基盤）

決定の経緯は [ADR 0001](adr/0001-web-ui-and-datastore.md) を参照。

## 全体像

```mermaid
flowchart LR
  subgraph Cloud[無料枠のクラウド]
    UI[React UI<br/>Cloudflare Pages]
    SB[(Supabase<br/>Postgres / Auth / Storage)]
    EF[Edge Functions<br/>Discord 通知など]
  end
  GA[GitHub Actions<br/>Stage 1 候補発掘] -->|upsert| SB
  UI -->|supabase-js + RLS| SB
  SB -->|trigger / pg_cron| SB
  SB --> EF
  W[Python ワーカー<br/>当面ローカル] -->|ジョブ取得・結果書き戻し| SB
  W --> YT[YouTube]
  SB -->|pg_dump| Drive[Google Drive バックアップ]
```

## 責務の分担

| 層 | 担当 |
|---|---|
| React UI | 一覧・詳細・承認/却下/タグ編集・反響の可視化 |
| Postgres | データの正、状態遷移、次ジョブの投入、定期処理（`pg_cron`） |
| Edge Functions | 外部への薄い呼び出し（Discord 通知等） |
| Python ワーカー | 動画取得・解析・編集・アップロード・証跡取得 |
| GitHub Actions | 毎日の候補発掘 |

## ジョブ基盤

重い処理は `jobs` テーブルに積み、ワーカーがポーリングして実行する。UI や Actions はジョブを積むだけで、実行場所を知らない。

### ジョブ種別

| type | 処理 | 特性 |
|---|---|---|
| `fetch_video` | 動画ダウンロード | 通信主体 |
| `analyze` | 見どころ解析 | CPU 重（将来 GPU の可能性） |
| `render_short` | ffmpeg でショート編集 | CPU 重・並列化しやすい |
| `upload` | YouTube 非公開アップロード | 認証・クォータ制限 |
| `capture_evidence` | 許諾証跡の取得 | 軽量・承認時に即時 |
| `cleanup` | 中間ファイル清掃 | 軽量 |

```mermaid
flowchart LR
  F[fetch_video] --> A[analyze] --> R[render_short] --> U[upload] --> C[cleanup]
```

### `jobs` テーブルの要点

- 主要列: `id` / `type` / `pipeline_run_id` / `payload` / `status`(`queued`・`running`・`succeeded`・`failed`) / `attempts` / `locked_by` / `locked_at` / `result` / `error`
- 取得は `FOR UPDATE SKIP LOCKED` で二重実行を防ぐ。
- `locked_at` のタイムアウトで滞留ジョブを再キューする。
- 各ジョブは冪等に作り、リトライ上限を持つ。
- 前ステージ成功時に次ステージを自動で積む。

## 拡張ポイント

### 1. ワーカーの実行場所（ローカル → クラウド課金）

- ワーカーは環境変数（DB 接続先・Storage 認証）だけで動く設計とし、ローカル絶対パスに依存しない。
- `--types` でワーカーの担当ジョブ種別を指定できる（例: `--types fetch_video,upload`）。
- 必要な種別だけをクラウドへ移す。同じコードを Docker イメージ化して実行する。

| 段階 | 構成 | 月額の目安（概算・要再確認） |
|---|---|---|
| 現在 | ローカル 1 ワーカー | 0 円 |
| 次 | 重い種別のみ従量課金クラウド（Cloud Run Jobs / Fly.io Machines / Modal 等） | 数百円〜1,000 円程度 |
| さらに先 | 複数並列・ローカルと併用 | 処理量に比例 |

- 前提は 1 日 1 本・1 本 20〜30 分処理。GPU が必要な処理を入れると桁が変わる。
- 中間成果物は、同一マシン内ではローカルディスクを共有。別マシンへ分けるときは R2 等のオブジェクトストレージを挟む。無料枠の Storage 1GB には動画は載らない。

### 2. API 層（FastAPI）の後付け

当面は不要。次の場合に追加を検討する。

- UI から Python 資産を呼ぶ必要が出た。
- RLS だけでは守りきれない処理が増えた。
- 複雑な集計（反響分析）が SQL のビューや関数で収まらない。

### 3. Supabase の有料化

- 目安は Pro プラン月額約 25 ドル。
- 検討のきっかけは、DB 500MB / Storage 1GB 超過、自動バックアップ、休止回避の必要性。

### 4. 反響分析（#9）

- 反響の時系列を別テーブルに追加し、UI のタブとして足す。取得は新しいジョブ種別（例: `fetch_metrics`）として追加する。

## 無料枠運用の注意

- 無料プロジェクトは 7 日間アクセスがないと休止する。毎日の Actions 実行で回避できる見込み。
- 無料枠・料金は変更され得る。採用時と定期的に公式ページで確認する。
- `service_role` キーは Actions シークレットとローカル環境変数にのみ置き、UI には載せない。
