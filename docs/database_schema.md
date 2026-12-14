# データベーススキーマ仕様書

関連: [ADR 0001](adr/0001-web-ui-and-datastore.md) / [アーキテクチャ](architecture.md) / マイグレーション: `supabase/migrations/`

---

## 1. ER 図

```mermaid
erDiagram
    channels {
        uuid id PK
        varchar channel_id UK
        varchar name
        varchar handle
        channel_status status
        integer priority_weight
        weight_mode weight_mode
    }
    candidates {
        uuid id PK
        varchar channel_id UK
        varchar name
        candidate_status status
        integer subscribers
        varchar clip_saturation_status
    }
    evidences {
        uuid id PK
        varchar channel_id
        text storage_path UK
        char sha256
        timestamptz captured_at
    }
    processed_videos {
        uuid id PK
        varchar channel_id
        processed_video_status status
        varchar uploaded_video_id UK
        varchar idempotency_key UK
        varchar title
    }
    processed_video_sources {
        uuid id PK
        uuid processed_video_id FK
        varchar source_video_id
        varchar source_channel_id
    }
    jobs {
        uuid id PK
        job_type type
        uuid pipeline_run_id
        job_status status
        uuid lease_token
        timestamptz lease_expires_at
    }

    processed_videos ||--o{ processed_video_sources : "N:N 元配信参照"
    channels ||--o{ evidences : "channel_id 紐付け"
    candidates ||--o{ evidences : "承認前証跡"
    channels ||--o{ processed_videos : "channel_id 紐付け"
```

---

## 2. テーブル一覧

| テーブル | 役割 | 主キー / 一意制約 | 備考 |
|---|---|---|---|
| `channels` | 承認済みチャンネル台帳 | `id` (UUID PK) / `channel_id` (UNIQUE) | 削除せず `status` で管理し再発掘を防止 |
| `candidates` | 発掘候補チャンネル | `id` (UUID PK) / `channel_id` (UNIQUE) | `channel_id` で冪等 upsert |
| `evidences` | 許諾証跡メタデータ | `id` (UUID PK) / `storage_path` (UNIQUE) | **追記専用**（UPDATE/DELETE 禁止）・`sha256` 固定 64 文字 |
| `processed_videos` | 切り抜き成果物（1 本 = 1 行） | `id` (UUID PK) / `uploaded_video_id`・`idempotency_key` (UNIQUE) | 二重アップロード防止（#68 / #94 整合） |
| `processed_video_sources` | 切り抜き動画と元配信の N 対 N 中間テーブル | `id` (UUID PK) / `(processed_video_id, source_video_id)` (UNIQUE) | 1 配信→複数切り抜き・複数配信→1 まとめ両対応 |
| `jobs` | 重い処理のジョブキュー | `id` (UUID PK) | `FOR UPDATE SKIP LOCKED` + `lease_token` 方式 |

---

## 3. ENUM 型・状態一覧

| ENUM 型 | 取り得る値 | 用途・遷移メモ |
|---|---|---|
| `channel_status` | `approved`, `paused`, `archived` | `approved`（稼働中）⇄ `paused`（一時停止）→ `archived`（運用終了・再発掘防止のためレコード保持） |
| `weight_mode` | `manual`, `auto` | `priority_weight`（0〜100、既定 50）を手動管理するか反響分析（#9）で自動調整するか |
| `candidate_status` | `pending_review`, `approved`, `rejected`, `hold` | `pending_review` → `approved`（証跡必須）/ `rejected` / `hold` |
| `processed_video_status` | `processing`, `uploaded_private`, `uploaded_unlisted`, `published`, `failed`, `deleted` | `processing` → `uploaded_private` → `published`（または `failed` / `deleted`） |
| `job_type` | `fetch_video`, `analyze`, `render_short`, `upload`, `capture_evidence`, `cleanup` | パイプライン各ステージの種別 |
| `job_status` | `queued`, `running`, `succeeded`, `failed` | `queued` → `running` → `succeeded` / `failed`（リース切れ時は `pg_cron` で `queued` へ戻す） |

---

## 4. セキュリティ・マイグレーション方針

- **2 ファイル分離**: `0001_initial_schema.sql`（純粋 PostgreSQL DDL）と `0002_supabase_rls.sql`（Supabase Auth 向け RLS）を分離し、他 Postgres への移行性を確保。
- **RLS**: 全 6 テーブルで `ENABLE ROW LEVEL SECURITY` を有効化し、`anon` ロールから全権限を `REVOKE`。
- **サインアップ無効化**: `supabase/config.toml` で `[auth] enable_signup = false` を明示。
- **最小権限 RLS**:
  - `channels` / `candidates`: `authenticated` は `SELECT` / `INSERT` / `UPDATE` のみ許可し、`DELETE` を禁止（`archived` 保持・誤削除防止）。※承認時の証跡存在チェック強制（RPC 経由限定）は `#20` で導入。
  - `evidences` / `processed_videos` / `processed_video_sources`: `authenticated` は `SELECT` のみ許可（書き込みは Storage 保存確認や投稿処理を行う `service_role` 経由に限定し、証跡・冪等キーの改ざん・削除を防止）。
  - `jobs`: `authenticated` は `SELECT` と初期状態（`status = 'queued'`, `attempts = 0`, リース/結果列 `NULL`）での `INSERT` のみ許可（取得・リース・完了記録は `service_role` のみ）。
