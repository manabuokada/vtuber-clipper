-- 0001_initial_schema.sql
-- 純粋な PostgreSQL 標準 DDL（Supabase 固有記述を含まない）
-- 関連: Issue #92 / ADR 0001 (docs/adr/0001-web-ui-and-datastore.md)

-- 列挙型（ENUM）定義（冪等作成）
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'channel_status') THEN
        CREATE TYPE channel_status AS ENUM ('approved', 'paused', 'archived');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'weight_mode') THEN
        CREATE TYPE weight_mode AS ENUM ('manual', 'auto');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'candidate_status') THEN
        CREATE TYPE candidate_status AS ENUM ('pending_review', 'approved', 'rejected', 'hold');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'job_type') THEN
        CREATE TYPE job_type AS ENUM (
            'fetch_video',
            'analyze',
            'render_short',
            'upload',
            'capture_evidence',
            'cleanup'
        );
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'job_status') THEN
        CREATE TYPE job_status AS ENUM ('queued', 'running', 'succeeded', 'failed');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'processed_video_status') THEN
        CREATE TYPE processed_video_status AS ENUM (
            'processing',
            'uploaded_private',
            'uploaded_unlisted',
            'published',
            'failed',
            'deleted'
        );
    END IF;
END
$$;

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

-- 1. channels
CREATE TABLE IF NOT EXISTS channels (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id VARCHAR(64) NOT NULL UNIQUE,
    name VARCHAR(255) NOT NULL,
    handle VARCHAR(128),
    channel_url TEXT,
    status channel_status NOT NULL DEFAULT 'approved',
    status_reason TEXT NOT NULL DEFAULT '',
    priority_weight INTEGER NOT NULL DEFAULT 50
        CHECK (priority_weight >= 0 AND priority_weight <= 100),
    weight_mode weight_mode NOT NULL DEFAULT 'manual',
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

COMMENT ON TABLE channels IS '承認済みチャンネル台帳（削除せず status で管理し再発掘を防止）';
COMMENT ON COLUMN channels.id IS 'サロゲート主キー（UUID）';
COMMENT ON COLUMN channels.channel_id IS 'YouTube チャンネル ID（一意制約・upsert キー）';
COMMENT ON COLUMN channels.name IS 'チャンネル名';
COMMENT ON COLUMN channels.handle IS 'YouTube ハンドル（@xxx）';
COMMENT ON COLUMN channels.channel_url IS 'チャンネル URL';
COMMENT ON COLUMN channels.status IS '運用状態: approved=稼働中 / paused=一時停止 / archived=運用終了';
COMMENT ON COLUMN channels.status_reason IS 'ステータス変更理由メモ';
COMMENT ON COLUMN channels.priority_weight IS '処理優先度の重み（0〜100、既定 50）';
COMMENT ON COLUMN channels.weight_mode IS '重み更新方式: manual=手動 / auto=反響分析(#9)からの自動調整';
COMMENT ON COLUMN channels.approved_at IS '承認日時';
COMMENT ON COLUMN channels.clip_tags IS 'チャンネル固有の切り抜きタグ一覧（JSON 配列）';
COMMENT ON COLUMN channels.exclude_rules IS '切り抜き除外ルール一覧（JSON 配列）';
COMMENT ON COLUMN channels.guideline_excerpt IS '許諾ガイドラインの抜粋';
COMMENT ON COLUMN channels.guideline_url IS '外部ガイドライン URL';
COMMENT ON COLUMN channels.memo IS '運用メモ';
COMMENT ON COLUMN channels.raw_extra IS 'YAML 移行時の未構造化フィールド退避領域';
COMMENT ON COLUMN channels.created_at IS 'レコード作成日時';
COMMENT ON COLUMN channels.updated_at IS 'レコード更新日時（トリガー自動更新）';

CREATE INDEX IF NOT EXISTS idx_channels_status_weight
    ON channels (status, priority_weight DESC);

DROP TRIGGER IF EXISTS trg_channels_updated_at ON channels;
CREATE TRIGGER trg_channels_updated_at
    BEFORE UPDATE ON channels
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 2. candidates
CREATE TABLE IF NOT EXISTS candidates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id VARCHAR(64) NOT NULL UNIQUE,
    name VARCHAR(255) NOT NULL,
    handle VARCHAR(128),
    channel_url TEXT,
    status candidate_status NOT NULL DEFAULT 'pending_review',
    subscribers INTEGER,
    video_count INTEGER,
    clip_saturation_status VARCHAR(64),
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

COMMENT ON TABLE candidates IS '発掘候補チャンネル（channel_id でユニーク・再取り込み冪等）';
COMMENT ON COLUMN candidates.id IS 'サロゲート主キー（UUID）';
COMMENT ON COLUMN candidates.channel_id IS 'YouTube チャンネル ID（一意制約・再取り込み冪等キー）';
COMMENT ON COLUMN candidates.name IS 'チャンネル名';
COMMENT ON COLUMN candidates.handle IS 'YouTube ハンドル（@xxx）';
COMMENT ON COLUMN candidates.channel_url IS 'チャンネル URL';
COMMENT ON COLUMN candidates.status IS '審査状態: pending_review / approved / rejected / hold';
COMMENT ON COLUMN candidates.subscribers IS '登録者数';
COMMENT ON COLUMN candidates.video_count IS '公開動画本数';
COMMENT ON COLUMN candidates.clip_saturation_status IS '第三者切り抜きの競合度判定ステータス';
COMMENT ON COLUMN candidates.third_party_clip_count IS '第三者切り抜き件数';
COMMENT ON COLUMN candidates.guideline_excerpt IS '許諾ガイドラインの抜粋';
COMMENT ON COLUMN candidates.sample_video_url IS '確認用サンプル動画 URL';
COMMENT ON COLUMN candidates.has_ja_subs IS '日本語字幕の有無';
COMMENT ON COLUMN candidates.has_live_chat IS 'ライブチャットの有無';
COMMENT ON COLUMN candidates.review_note IS '却下・保留時の理由メモ';
COMMENT ON COLUMN candidates.discovered_at IS '候補発見日時';
COMMENT ON COLUMN candidates.enriched_at IS '字幕/チャット補完日時';
COMMENT ON COLUMN candidates.raw_extra IS 'YAML 移行時の未構造化フィールド退避領域';
COMMENT ON COLUMN candidates.created_at IS 'レコード作成日時';
COMMENT ON COLUMN candidates.updated_at IS 'レコード更新日時（トリガー自動更新）';

CREATE INDEX IF NOT EXISTS idx_candidates_status_discovered
    ON candidates (status, discovered_at DESC);

DROP TRIGGER IF EXISTS trg_candidates_updated_at ON candidates;
CREATE TRIGGER trg_candidates_updated_at
    BEFORE UPDATE ON candidates
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 3. evidences
CREATE TABLE IF NOT EXISTS evidences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id VARCHAR(64) NOT NULL,
    storage_path TEXT NOT NULL UNIQUE,
    sha256 CHAR(64) NOT NULL CHECK (char_length(sha256) = 64),
    source_url TEXT,
    guideline_url TEXT,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE evidences IS '許諾証跡メタデータ（追記専用・上書き/削除禁止）';
COMMENT ON COLUMN evidences.id IS '証跡レコード ID（UUID）';
COMMENT ON COLUMN evidences.channel_id IS '対象 YouTube チャンネル ID';
COMMENT ON COLUMN evidences.storage_path IS 'Supabase Storage 内の証跡オブジェクトパス（SHA-256 含み不変）';
COMMENT ON COLUMN evidences.sha256 IS '証跡ファイル本体の SHA-256 ハッシュ（固定 64 文字）';
COMMENT ON COLUMN evidences.source_url IS '証跡取得元の動画/チャンネル URL';
COMMENT ON COLUMN evidences.guideline_url IS '外部ガイドライン URL';
COMMENT ON COLUMN evidences.captured_at IS '証跡取得日時';
COMMENT ON COLUMN evidences.created_at IS 'レコード作成日時';

CREATE INDEX IF NOT EXISTS idx_evidences_channel_captured
    ON evidences (channel_id, captured_at DESC);

-- 4. processed_videos
CREATE TABLE IF NOT EXISTS processed_videos (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id VARCHAR(64) NOT NULL,
    status processed_video_status NOT NULL DEFAULT 'processing',
    uploaded_video_id VARCHAR(64) UNIQUE,
    idempotency_key VARCHAR(128) UNIQUE,
    title VARCHAR(255) NOT NULL DEFAULT '',
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE processed_videos IS '処理済み・YouTube 投稿済み切り抜き動画（成果物 1 本 = 1 行）';
COMMENT ON COLUMN processed_videos.id IS 'サロゲート主キー（UUID）';
COMMENT ON COLUMN processed_videos.channel_id IS '主対象 YouTube チャンネル ID';
COMMENT ON COLUMN processed_videos.status IS '処理・公開状態: processing / uploaded_private / uploaded_unlisted / published / failed / deleted';
COMMENT ON COLUMN processed_videos.uploaded_video_id IS 'アップロード先の YouTube 動画 ID（一意制約）';
COMMENT ON COLUMN processed_videos.idempotency_key IS '二重アップロード防止用の冪等キー（#68 / #94 整合）';
COMMENT ON COLUMN processed_videos.title IS '投稿動画タイトル';
COMMENT ON COLUMN processed_videos.processed_at IS '処理完了日時';
COMMENT ON COLUMN processed_videos.created_at IS 'レコード作成日時';
COMMENT ON COLUMN processed_videos.updated_at IS 'レコード更新日時（トリガー自動更新）';

CREATE INDEX IF NOT EXISTS idx_processed_videos_channel_processed
    ON processed_videos (channel_id, processed_at DESC);

DROP TRIGGER IF EXISTS trg_processed_videos_updated_at ON processed_videos;
CREATE TRIGGER trg_processed_videos_updated_at
    BEFORE UPDATE ON processed_videos
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- 4b. processed_video_sources（元配信と切り抜き動画の N 対 N 中間テーブル）
CREATE TABLE IF NOT EXISTS processed_video_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    processed_video_id UUID NOT NULL REFERENCES processed_videos(id) ON DELETE CASCADE,
    source_video_id VARCHAR(64) NOT NULL,
    source_channel_id VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (processed_video_id, source_video_id)
);

COMMENT ON TABLE processed_video_sources IS '切り抜き動画と元配信の N 対 N 関連（1 配信から複数切り抜き・複数配信から 1 まとめに対応）';
COMMENT ON COLUMN processed_video_sources.id IS 'サロゲート主キー（UUID）';
COMMENT ON COLUMN processed_video_sources.processed_video_id IS 'processed_videos.id への外部キー';
COMMENT ON COLUMN processed_video_sources.source_video_id IS '元配信の YouTube 動画 ID';
COMMENT ON COLUMN processed_video_sources.source_channel_id IS '元配信の YouTube チャンネル ID（コラボ等での複数チャンネル参照用）';
COMMENT ON COLUMN processed_video_sources.created_at IS 'レコード作成日時';

CREATE INDEX IF NOT EXISTS idx_processed_video_sources_source_video
    ON processed_video_sources (source_video_id);

-- 5. jobs
CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type job_type NOT NULL,
    pipeline_run_id UUID,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status job_status NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    lease_token UUID,
    lease_expires_at TIMESTAMPTZ,
    locked_by VARCHAR(128),
    locked_at TIMESTAMPTZ,
    result JSONB,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE jobs IS '重い処理のジョブキュー（FOR UPDATE SKIP LOCKED + リース方式）';
COMMENT ON COLUMN jobs.id IS 'ジョブ ID（UUID）';
COMMENT ON COLUMN jobs.type IS 'ジョブ種別: fetch_video / analyze / render_short / upload / capture_evidence / cleanup';
COMMENT ON COLUMN jobs.pipeline_run_id IS '同一パイプライン実行を束ねる ID';
COMMENT ON COLUMN jobs.payload IS 'ジョブ入力パラメータ（JSON）';
COMMENT ON COLUMN jobs.status IS '実行状態: queued / running / succeeded / failed';
COMMENT ON COLUMN jobs.attempts IS '試行回数';
COMMENT ON COLUMN jobs.max_attempts IS '最大試行回数';
COMMENT ON COLUMN jobs.lease_token IS '実行権の一意トークン（古い実行者の完了書き戻し拒否用）';
COMMENT ON COLUMN jobs.lease_expires_at IS 'リース期限（期限切れ時は pg_cron で再キュー）';
COMMENT ON COLUMN jobs.locked_by IS '実行中ワーカー識別子';
COMMENT ON COLUMN jobs.locked_at IS 'ロック取得日時';
COMMENT ON COLUMN jobs.result IS '実行結果（JSON）';
COMMENT ON COLUMN jobs.error IS '失敗時エラーメッセージ';
COMMENT ON COLUMN jobs.created_at IS 'レコード作成日時';
COMMENT ON COLUMN jobs.updated_at IS 'レコード更新日時（トリガー自動更新）';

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
