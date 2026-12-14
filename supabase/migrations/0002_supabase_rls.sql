-- 0002_supabase_rls.sql
-- Supabase Auth（単一管理者・サインアップ無効）向けの RLS ポリシー定義
-- 関連: Issue #92 / ADR 0001
-- 他 Postgres へ移行する場合は本ファイルのみ認証基盤に合わせて差し替える。

-- 全 6 テーブルで RLS を有効化
ALTER TABLE channels ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidences ENABLE ROW LEVEL SECURITY;
ALTER TABLE processed_videos ENABLE ROW LEVEL SECURITY;
ALTER TABLE processed_video_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;

-- 未認証ロール (anon) からのアクセスを明示的に拒否
REVOKE ALL ON TABLE channels FROM anon;
REVOKE ALL ON TABLE candidates FROM anon;
REVOKE ALL ON TABLE evidences FROM anon;
REVOKE ALL ON TABLE processed_videos FROM anon;
REVOKE ALL ON TABLE processed_video_sources FROM anon;
REVOKE ALL ON TABLE jobs FROM anon;

-- channels: 認証済み管理者のみ読み書き可
DROP POLICY IF EXISTS "authenticated_all_channels" ON channels;
CREATE POLICY "authenticated_all_channels"
    ON channels
    FOR ALL
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- candidates: 認証済み管理者のみ読み書き可
DROP POLICY IF EXISTS "authenticated_all_candidates" ON candidates;
CREATE POLICY "authenticated_all_candidates"
    ON candidates
    FOR ALL
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- evidences: 追記専用（上書き・削除不可）のため SELECT / INSERT のみ許可
DROP POLICY IF EXISTS "authenticated_select_evidences" ON evidences;
CREATE POLICY "authenticated_select_evidences"
    ON evidences
    FOR SELECT
    TO authenticated
    USING (true);

DROP POLICY IF EXISTS "authenticated_insert_evidences" ON evidences;
CREATE POLICY "authenticated_insert_evidences"
    ON evidences
    FOR INSERT
    TO authenticated
    WITH CHECK (true);

-- processed_videos: 認証済み管理者のみ読み書き可
DROP POLICY IF EXISTS "authenticated_all_processed_videos" ON processed_videos;
CREATE POLICY "authenticated_all_processed_videos"
    ON processed_videos
    FOR ALL
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- processed_video_sources: 認証済み管理者のみ読み書き可
DROP POLICY IF EXISTS "authenticated_all_processed_video_sources" ON processed_video_sources;
CREATE POLICY "authenticated_all_processed_video_sources"
    ON processed_video_sources
    FOR ALL
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- jobs: 認証済み管理者のみ閲覧・ジョブ投入可
DROP POLICY IF EXISTS "authenticated_select_jobs" ON jobs;
CREATE POLICY "authenticated_select_jobs"
    ON jobs
    FOR SELECT
    TO authenticated
    USING (true);

DROP POLICY IF EXISTS "authenticated_insert_jobs" ON jobs;
CREATE POLICY "authenticated_insert_jobs"
    ON jobs
    FOR INSERT
    TO authenticated
    WITH CHECK (true);
