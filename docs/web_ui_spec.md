# Web 管理画面 仕様書

関連: [ADR 0001](adr/0001-web-ui-and-datastore.md) / [アーキテクチャ](architecture.md) / [DB スキーマ仕様書](database_schema.md)（PR #100）/ Issue #8・#19・#20・#21・#102

---

## 1. 前提・認証・セキュリティ

- **技術スタック**: React + Vite + TypeScript（静的ホスティング: Cloudflare Pages 等）
- **データアクセス**: `supabase-js` で RLS 経由の直接アクセス（`service_role` キーは UI に一切載せない）
- **認証**: Supabase Auth（単一管理者・`supabase/config.toml` で `enable_signup = false`）
  - 未認証時は `/login` へリダイレクトし、データ本体は表示しない（RLS でも `anon` を全拒否）
  - 認証トークンは `Authorization` ヘッダ方式（Cookie 認証にしないため CSRF リスクを回避）
- **URL 識別子**: 詳細画面の URL パラメータには全テーブル共通のサロゲート主キー（`id`: PostgreSQL 標準 `gen_random_uuid()` による UUID v4）を使用する。推測不能であり、YouTube 固有 ID を URL に露出せず、将来のプラットフォーム拡張にも対応できる。
- **表示安全性**: 許諾証跡本文・チャンネル概要欄・タイトル等の外部由来テキストはすべてエスケープして描画（`dangerouslySetInnerHTML` 禁止）、外部リンクは `http://` / `https://` のみ許可し `rel="noopener noreferrer"` を付与

---

## 2. 画面一覧・安定 URL 設計（Phase 区分）

| URL | 画面名 | Phase 1（#19 閲覧） | Phase 2（#20 操作） | Phase 3（#21 通知連携） |
|---|---|---|---|---|
| `/login` | ログイン | メール＋パスワード認証 | 同左 | 同左 |
| `/` | ダッシュボード | 運用サマリー（未審査候補数・稼働チャンネル数・直近投稿動画・失敗ジョブ数） | — | 未審査一覧へのクイック導線 |
| `/candidates` | 候補チャンネル一覧 | 一覧表示・`status` / 登録者数 / 競合度での絞り込み・並び替え | — | 通知からの未審査一覧リンク先 |
| `/candidates/:id` | 候補チャンネル詳細 | 許諾抜粋・サンプル動画リンク・取得済み証跡（Storage 本文・SHA-256）閲覧 | 証跡取得（`capture_evidence` ジョブ投入）・承認・却下・保留 | 通知からのディープリンク先・「次の未審査候補へ」ナビ |
| `/channels` | 承認済みチャンネル一覧 | 一覧表示・`status`（`approved`/`paused`/`archived`）・`priority_weight` 並び替え | — | — |
| `/channels/:id` | 承認済みチャンネル詳細 | タグ・除外ルール・許諾抜粋・証跡一覧・関連投稿動画一覧 | `status`・`status_reason`・`priority_weight`・`weight_mode`・タグ・除外ルール・メモ編集 | — |
| `/videos` | 処理済み・投稿済み動画一覧 | `processed_videos` 一覧・元配信リンク（`processed_video_sources`）・YouTube Studio リンク・`status` 絞り込み | — | — |
| `/jobs` | ジョブ実行状況一覧 | `jobs` の状態（`queued`/`running`/`succeeded`/`failed`）・エラー内容・試行回数確認 | — | — |

---

## 3. 承認フロー（証跡取得 → 人間確認 → 承認）

```mermaid
flowchart TD
    A["/candidates/:id を開く"] --> B{"evidences に<br/>取得済み証跡あり？"}
    B -- いいえ --> C["承認ボタンは無効（disabled）<br/>「証跡を取得」ボタンを表示"]
    C --> D["「証跡を取得」押下<br/>→ jobs に capture_evidence 投入"]
    D --> E{"取得成功？"}
    E -- 失敗 --> F["エラー表示・保留維持<br/>再取得ボタンを表示"]
    E -- 成功 --> G["ワーカーが Storage 保存 → evidences 行コミット"]
    G --> H["取得済み証跡（本文・SHA-256）を画面に表示"]
    B -- はい --> H
    H --> I["人間が内容を確認し<br/>承認 / 却下 / 保留 を選択"]
    I --> J["確認ダイアログ表示<br/>（自動承認は禁止）"]
    J -- 承認確定 --> K["Postgres 関数（単一トランザクション）で<br/>channels upsert ＋ candidates.status = approved"]
    K --> L{"RPC 応答"}
    L -- 成功 --> M["承認完了を表示（/channels/:id へ遷移可）"]
    L -- DBエラー --> N["ロールバック（元の status を維持）<br/>エラー表示・冪等に再試行可能"]
    L -- 通信断等で結果不明 --> P["candidates.status を再取得して判定<br/>（approved なら完了表示 / 未承認なら再試行）"]
    J -- 却下/保留確定 --> O["review_note 保存<br/>candidates.status = rejected / hold"]
```

- **原則**:
  - 証跡未取得（`evidences` に該当 `channel_id` のレコードが 0 件）の候補は承認できない。
  - 承認・却下・保留はいずれも明示的なボタン操作＋確認ダイアログ経由とし、自動承認は行わない。
  - **承認確定の原子性・冪等性**: `channels` への upsert と `candidates.status = 'approved'` の更新は Postgres の RPC 関数（単一トランザクション）で一体実行する。DB エラー時はロールバックされ、`candidates.status` は元の状態（`pending_review` / `hold`）のまま維持し、画面にエラーを表示する。通信断等で RPC の結果が不明な場合は、表示結果を決める前に `candidates.status` を再取得し、承認済みなら完了表示、未承認なら再試行を案内する。`channels.channel_id` の一意制約による upsert のため、再試行を繰り返してもデータ整合性は崩れない。

---

## 4. 画面項目 × DB カラム対応表（PR #100 整合確認基準）

| 画面 | 対象テーブル | 読み取りカラム | 書き込みカラム（Phase 2） |
|---|---|---|---|
| `/candidates`・`/candidates/:id` | `candidates` | `id`, `channel_id`, `name`, `handle`, `channel_url`, `status`, `subscribers`, `video_count`, `clip_saturation_status`, `third_party_clip_count`, `guideline_excerpt`, `sample_video_url`, `has_ja_subs`, `has_live_chat`, `review_note`, `discovered_at`, `enriched_at` | `status`, `review_note`（承認時は RPC 関数経由） |
| `/candidates/:id`・`/channels/:id` | `evidences` | `id`, `channel_id`, `storage_path`, `sha256`, `source_url`, `guideline_url`, `captured_at`（＋Storage から本文取得） | なし（ワーカーが Storage 保存後に INSERT。UI からの UPDATE/DELETE 不可） |
| `/channels`・`/channels/:id` | `channels` | `id`, `channel_id`, `name`, `handle`, `channel_url`, `status`, `status_reason`, `priority_weight`, `weight_mode`, `approved_at`, `clip_tags`, `exclude_rules`, `guideline_excerpt`, `guideline_url`, `memo`, `updated_at` | `status`, `status_reason`, `priority_weight`, `weight_mode`, `clip_tags`, `exclude_rules`, `memo`（承認時は RPC 関数経由で upsert） |
| `/videos`・`/channels/:id` | `processed_videos` + `processed_video_sources` | `processed_videos`: `id`, `channel_id`, `status`, `uploaded_video_id`, `title`, `processed_at`<br>`processed_video_sources`: `processed_video_id`（`processed_videos.id` との結合キー）, `source_video_id`, `source_channel_id` | なし（Phase 1〜2 は閲覧専用） |
| `/jobs`・`/candidates/:id` | `jobs` | `id`, `type`, `pipeline_run_id`, `payload`, `status`, `attempts`, `max_attempts`, `locked_by`, `locked_at`, `error`, `created_at`, `updated_at` | `type`, `payload`（`capture_evidence` 等のジョブ投入 INSERT のみ） |

---

## 5. 今後の拡張ポイント（Phase 4 以降）

1. **反響分析（#9）と `priority_weight` 自動調整連携**:
   - `/analytics`（または `/channels/:id`・`/videos` 内タブ）を追加し、投稿済み動画の再生数・高評価・コメント推移をグラフ表示する。
   - `channels.weight_mode = 'auto'` と連携し、反響指標に基づく `priority_weight` 自動調整の履歴確認・手動上書きを行えるようにする。
2. **ジョブの手動操作（#94 拡張）**:
   - `/jobs` から失敗ジョブ（`status = 'failed'`）の再キュー投入や、特定動画 URL を指定した手動パイプライン起動を行えるようにする。
3. **API 層（FastAPI）後付けに耐えるフロントエンド境界（ADR 0001 準拠）**:
   - UI コンポーネントから `supabase-js` を直接呼び出さず、`src/lib/api/`（データアクセス層）に集約する。将来 FastAPI 等の API 層を導入する際も、`src/lib/api/` の実装差し替えのみで画面側への影響を局所化できる構成とする。
4. **マルチユーザー・ロール拡張余地**:
   - 当面は単一管理者（`authenticated`）前提だが、将来的に閲覧専用ユーザー等を追加する場合は `0002_supabase_rls.sql` のポリシーをロールベース（JWT クレーム / `user_roles` テーブル）へ拡張する。
