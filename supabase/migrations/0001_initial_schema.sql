-- 0001_initial_schema.sql
-- 純粋な PostgreSQL 標準 DDL（Supabase 固有記述を含まない）
-- 関連: Issue #92 / ADR 0001 (docs/adr/0001-web-ui-and-datastore.md)

-- updated_at 自動更新トリガー関数
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

-- 1. channels: 承認済みチャンネル台帳（削除せず status で管理し再発掘を防止）
CREATE TABLE IF NOT EXISTS channels (
    id TEXT PRIMARY KEY,                                            -- YouTube チャンネル ID（主キー）
    name TEXT NOT NULL,                                             -- チャンネル名
    handle TEXT,                                                    -- YouTube ハンドル（@xxx）
    channel_url TEXT,                                               -- チャンネル URL
    status TEXT NOT NULL DEFAULT 'approved'
        CHECK (status IN ('approved', 'paused', 'archived')),       -- 運用状態: approved=稼働中 / paused=一時停止 / archived=運用終了
    status_reason TEXT NOT NULL DEFAULT '',                         -- ステータス変更理由メモ
    priority_weight INTEGER NOT NULL DEFAULT 50
        CHECK (priority_weight >= 0 AND priority_weight <= 100),    -- 処理優先度の重み（0〜100、既定 50）
    weight_mode TEXT NOT NULL DEFAULT 'manual'
        CHECK (weight_mode IN ('manual', 'auto')),                  -- 重み更新方式: manual=手動 / auto=反響分析(#9)からの自動調整
    approved_at TIMESTAMPTZ,                                        -- 承認日時
    clip_tags JSONB NOT NULL DEFAULT '[]'::jsonb,                   -- チャンネル固有の切り抜きタグ一覧（JSON 配列）
    exclude_rules JSONB NOT NULL DEFAULT '[]'::jsonb,               -- 切り抜き除外ルール一覧（JSON 配列）
    guideline_excerpt TEXT NOT NULL DEFAULT '',                     -- 許諾ガイドラインの抜粋
    guideline_url TEXT NOT NULL DEFAULT '',                         -- 外部ガイドライン URL
    memo TEXT NOT NULL DEFAULT '',                                  -- 運用メモ
    raw_extra JSONB NOT NULL DEFAULT '{}'::jsonb,                   -- YAML 移行時の未構造化フィールド退避領域
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                  -- レコード作成日時
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()                   -- レコード更新日時（トリガー自動更新）
);

CREATE INDEX IF NOT EXISTS idx_channels_status_weight
    ON channels (status, priority_weight DESC);

DROP TRIGGER IF EXISTS trg_channels_updated_at ON channels;
CREATE TRIGGER trg_channels_updated_at
    BEFORE UPDATE ON channels
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 2. candidates: 発掘候補チャンネル（channel_id でユニーク・再取り込み冪等）
CREATE TABLE IF NOT EXISTS candidates (
    channel_id TEXT PRIMARY KEY,                                    -- YouTube チャンネル ID（主キー・再取り込み冪等）
    name TEXT NOT NULL,                                             -- チャンネル名
    handle TEXT,                                                    -- YouTube ハンドル（@xxx）
    channel_url TEXT,                                               -- チャンネル URL
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'approved', 'rejected', 'hold')), -- 審査状態
    subscribers INTEGER,                                            -- 登録者数
    video_count INTEGER,                                            -- 公開動画本数
    clip_saturation_status TEXT,                                    -- 第三者切り抜きの競合度判定ステータス
    third_party_clip_count INTEGER,                                 -- 第三者切り抜き件数
    guideline_excerpt TEXT NOT NULL DEFAULT '',                     -- 許諾ガイドラインの抜粋
    sample_video_url TEXT,                                          -- 確認用サンプル動画 URL
    has_ja_subs BOOLEAN,                                            -- 日本語字幕の有無
    has_live_chat BOOLEAN,                                          -- ライブチャットの有無
    review_note TEXT NOT NULL DEFAULT '',                           -- 却下・保留時の理由メモ
    discovered_at TIMESTAMPTZ,                                      -- 候補発見日時
    enriched_at TIMESTAMPTZ,                                        -- 字幕/チャット補完日時
    raw_extra JSONB NOT NULL DEFAULT '{}'::jsonb,                   -- YAML 移行時の未構造化フィールド退避領域
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                  -- レコード作成日時
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()                   -- レコード更新日時（トリガー自動更新）
);

CREATE INDEX IF NOT EXISTS idx_candidates_status_discovered
    ON candidates (status, discovered_at DESC);

DROP TRIGGER IF EXISTS trg_candidates_updated_at ON candidates;
CREATE TRIGGER trg_candidates_updated_at
    BEFORE UPDATE ON candidates
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 3. evidences: 許諾証跡メタデータ（追記専用・上書き/削除禁止）
CREATE TABLE IF NOT EXISTS evidences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),                  -- 証跡レコード ID（UUID）
    channel_id TEXT NOT NULL,                                       -- 対象 YouTube チャンネル ID
    storage_path TEXT NOT NULL UNIQUE,                              -- Supabase Storage 内の証跡オブジェクトパス（SHA-256 含み不変）
    sha256 TEXT NOT NULL CHECK (char_length(sha256) = 64),          -- 証跡ファイル本体の SHA-256 ハッシュ（64文字）
    source_url TEXT,                                                -- 証跡取得元の動画/チャンネル URL
    guideline_url TEXT,                                             -- 外部ガイドライン URL
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                 -- 証跡取得日時
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()                   -- レコード作成日時
);

CREATE INDEX IF NOT EXISTS idx_evidences_channel_captured
    ON evidences (channel_id, captured_at DESC);

-- 4. processed_videos: 処理済み・YouTube 投稿済み動画の履歴
CREATE TABLE IF NOT EXISTS processed_videos (
    source_video_id TEXT PRIMARY KEY,                               -- 元配信の YouTube 動画 ID（主キー）
    channel_id TEXT NOT NULL,                                       -- 元配信の YouTube チャンネル ID
    status TEXT NOT NULL,                                           -- 処理状態（uploaded_private 等）
    uploaded_video_id TEXT,                                         -- アップロード先の YouTube 動画 ID
    idempotency_key TEXT UNIQUE,                                    -- 二重アップロード防止用の冪等キー（#68 / #94 整合）
    title TEXT NOT NULL DEFAULT '',                                 -- 投稿動画タイトル
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                -- 処理完了日時
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                  -- レコード作成日時
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()                   -- レコード更新日時（トリガー自動更新）
);

CREATE INDEX IF NOT EXISTS idx_processed_videos_channel_processed
    ON processed_videos (channel_id, processed_at DESC);

DROP TRIGGER IF EXISTS trg_processed_videos_updated_at ON processed_videos;
CREATE TRIGGER trg_processed_videos_updated_at
    BEFORE UPDATE ON processed_videos
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 5. jobs: 重い処理のジョブキュー（FOR UPDATE SKIP LOCKED + リース方式）
CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),                  -- ジョブ ID（UUID）
    type TEXT NOT NULL
        CHECK (type IN (
            'fetch_video',
            'analyze',
            'render_short',
            'upload',
            'capture_evidence',
            'cleanup'
        )),                                                         -- ジョブ種別
    pipeline_run_id UUID,                                           -- 同一パイプライン実行を束ねる ID
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,                     -- ジョブ入力パラメータ（JSON）
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')), -- 実行状態
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),      -- 試行回数
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1), -- 最大試行回数
    lease_token UUID,                                               -- 実行権の一意トークン（古い実行者の完了書き戻し拒否用）
    lease_expires_at TIMESTAMPTZ,                                   -- リース期限（期限切れ時は pg_cron で再キュー）
    locked_by TEXT,                                                 -- 実行中ワーカー識別子
    locked_at TIMESTAMPTZ,                                          -- ロック取得日時
    result JSONB,                                                   -- 実行結果（JSON）
    error TEXT,                                                     -- 失敗時エラーメッセージ
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),                  -- レコード作成日時
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()                   -- レコード更新日時（トリガー自動更新）
);

CREATE INDEX IF NOT EXISTS idx_jobs_queued_type
    ON jobs (type, created_at ASC)
    WHERE status = 'queued';

CREATE INDEX IF NOT EXISTS idx_jobs_running_lease
    ON jobs (lease_expires_at ASC)
    WHERE status = 'running';

DROP TRIGGER IF EXISTS trg_jobs_updated_at ON jobs;
CREATE TRIGGER trg_jobs_updated_at
    BEFORE UPDATE ON jobs
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();
