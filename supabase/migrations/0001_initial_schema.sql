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

-- 1. channels: 承認済みチャンネル台帳
CREATE TABLE IF NOT EXISTS channels (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    handle TEXT,
    channel_url TEXT,
    status TEXT NOT NULL DEFAULT 'approved'
        CHECK (status IN ('approved', 'paused', 'archived')),
    status_reason TEXT NOT NULL DEFAULT '',
    priority_weight INTEGER NOT NULL DEFAULT 50
        CHECK (priority_weight >= 0 AND priority_weight <= 100),
    weight_mode TEXT NOT NULL DEFAULT 'manual'
        CHECK (weight_mode IN ('manual', 'auto')),
    approved_at TIMESTAMPTZ,
    clip_tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    exclude_rules JSONB NOT NULL DEFAULT '[]'::jsonb,
    guideline_excerpt TEXT NOT NULL DEFAULT '',
    guideline_url TEXT NOT NULL DEFAULT '',
    memo TEXT NOT NULL DEFAULT '',
    raw_extra JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    channel_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    handle TEXT,
    channel_url TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'approved', 'rejected', 'hold')),
    subscribers INTEGER,
    video_count INTEGER,
    clip_saturation_status TEXT,
    third_party_clip_count INTEGER,
    guideline_excerpt TEXT NOT NULL DEFAULT '',
    sample_video_url TEXT,
    has_ja_subs BOOLEAN,
    has_live_chat BOOLEAN,
    review_note TEXT NOT NULL DEFAULT '',
    discovered_at TIMESTAMPTZ,
    enriched_at TIMESTAMPTZ,
    raw_extra JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_candidates_status_discovered
    ON candidates (status, discovered_at DESC);

DROP TRIGGER IF EXISTS trg_candidates_updated_at ON candidates;
CREATE TRIGGER trg_candidates_updated_at
    BEFORE UPDATE ON candidates
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 3. evidences: 許諾証跡メタデータ（追記専用・上書き/削除なし）
CREATE TABLE IF NOT EXISTS evidences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id TEXT NOT NULL,
    storage_path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL CHECK (char_length(sha256) = 64),
    source_url TEXT,
    guideline_url TEXT,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_evidences_channel_captured
    ON evidences (channel_id, captured_at DESC);

-- 4. processed_videos: 処理済み・投稿済み動画履歴
CREATE TABLE IF NOT EXISTS processed_videos (
    source_video_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL,
    uploaded_video_id TEXT,
    idempotency_key TEXT UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type TEXT NOT NULL
        CHECK (type IN (
            'fetch_video',
            'analyze',
            'render_short',
            'upload',
            'capture_evidence',
            'cleanup'
        )),
    pipeline_run_id UUID,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    lease_token UUID,
    lease_expires_at TIMESTAMPTZ,
    locked_by TEXT,
    locked_at TIMESTAMPTZ,
    result JSONB,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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

-- テーブル・主要カラムコメント（Supabase Studio / psql \d+ で参照可能）
COMMENT ON TABLE channels IS '承認済みチャンネル台帳（削除せず status で管理し再発掘を防止）';
COMMENT ON COLUMN channels.id IS 'YouTube チャンネル ID（主キー）';
COMMENT ON COLUMN channels.status IS '運用状態: approved=稼働中 / paused=一時停止 / archived=運用終了';
COMMENT ON COLUMN channels.status_reason IS 'ステータス変更理由メモ';
COMMENT ON COLUMN channels.priority_weight IS '処理優先度の重み（0〜100、既定 50）';
COMMENT ON COLUMN channels.weight_mode IS '重み更新方式: manual=手動 / auto=反響分析(#9)からの自動調整';
COMMENT ON COLUMN channels.clip_tags IS 'チャンネル固有の切り抜きタグ一覧（JSON 配列）';
COMMENT ON COLUMN channels.exclude_rules IS '切り抜き除外ルール一覧（JSON 配列）';
COMMENT ON COLUMN channels.raw_extra IS 'YAML 移行時の未構造化フィールド退避領域';

COMMENT ON TABLE candidates IS '発掘候補チャンネル（channel_id でユニーク・再取り込み冪等）';
COMMENT ON COLUMN candidates.channel_id IS 'YouTube チャンネル ID（主キー）';
COMMENT ON COLUMN candidates.status IS '審査状態: pending_review / approved / rejected / hold';
COMMENT ON COLUMN candidates.clip_saturation_status IS '第三者切り抜きの競合度判定ステータス';
COMMENT ON COLUMN candidates.review_note IS '却下・保留時の理由メモ';

COMMENT ON TABLE evidences IS '許諾証跡メタデータ（追記専用・上書き/削除禁止）';
COMMENT ON COLUMN evidences.storage_path IS 'Supabase Storage 内の証跡オブジェクトパス（SHA-256 含み不変）';
COMMENT ON COLUMN evidences.sha256 IS '証跡ファイル本体の SHA-256 ハッシュ（64文字）';

COMMENT ON TABLE processed_videos IS '処理済み・YouTube 投稿済み動画の履歴';
COMMENT ON COLUMN processed_videos.source_video_id IS '元配信の YouTube 動画 ID（主キー）';
COMMENT ON COLUMN processed_videos.uploaded_video_id IS 'アップロード先の YouTube 動画 ID';
COMMENT ON COLUMN processed_videos.idempotency_key IS '二重アップロード防止用の冪等キー（#68 / #94 整合）';

COMMENT ON TABLE jobs IS '重い処理のジョブキュー（FOR UPDATE SKIP LOCKED + リース方式）';
COMMENT ON COLUMN jobs.type IS 'ジョブ種別: fetch_video / analyze / render_short / upload / capture_evidence / cleanup';
COMMENT ON COLUMN jobs.lease_token IS '実行権の一意トークン（古い実行者の完了書き戻し拒否用）';
COMMENT ON COLUMN jobs.lease_expires_at IS 'リース期限（期限切れ時は pg_cron で再キュー）';

