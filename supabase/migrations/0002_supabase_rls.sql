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

-- channels: 認証済み管理者は閲覧・登録・更新のみ可（DELETE 禁止: archived で保持）
DROP POLICY IF EXISTS "authenticated_all_channels" ON channels;
DROP POLICY IF EXISTS "authenticated_select_channels" ON channels;
CREATE POLICY "authenticated_select_channels"
    ON channels
    FOR SELECT
    TO authenticated
    USING (true);

DROP POLICY IF EXISTS "authenticated_insert_channels" ON channels;
CREATE POLICY "authenticated_insert_channels"
    ON channels
    FOR INSERT
    TO authenticated
    WITH CHECK (true);

DROP POLICY IF EXISTS "authenticated_update_channels" ON channels;
CREATE POLICY "authenticated_update_channels"
    ON channels
    FOR UPDATE
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- candidates: 認証済み管理者は閲覧・登録・更新のみ可（DELETE 禁止）
DROP POLICY IF EXISTS "authenticated_all_candidates" ON candidates;
DROP POLICY IF EXISTS "authenticated_select_candidates" ON candidates;
CREATE POLICY "authenticated_select_candidates"
    ON candidates
    FOR SELECT
    TO authenticated
    USING (true);

DROP POLICY IF EXISTS "authenticated_insert_candidates" ON candidates;
CREATE POLICY "authenticated_insert_candidates"
    ON candidates
    FOR INSERT
    TO authenticated
    WITH CHECK (true);

DROP POLICY IF EXISTS "authenticated_update_candidates" ON candidates;
CREATE POLICY "authenticated_update_candidates"
    ON candidates
    FOR UPDATE
    TO authenticated
    USING (true)
    WITH CHECK (true);

-- evidences: 追記専用（Storage 保存成功後に service_role 経由でのみ登録、authenticated は閲覧のみ）
DROP POLICY IF EXISTS "authenticated_select_evidences" ON evidences;
DROP POLICY IF EXISTS "authenticated_insert_evidences" ON evidences;
CREATE POLICY "authenticated_select_evidences"
    ON evidences
    FOR SELECT
    TO authenticated
    USING (true);

-- processed_videos: 投稿履歴・冪等キー保護のため authenticated は閲覧のみ（書き込みは service_role のみ）
DROP POLICY IF EXISTS "authenticated_all_processed_videos" ON processed_videos;
DROP POLICY IF EXISTS "authenticated_select_processed_videos" ON processed_videos;
CREATE POLICY "authenticated_select_processed_videos"
    ON processed_videos
    FOR SELECT
    TO authenticated
    USING (true);

-- processed_video_sources: 投稿元配信の履歴保護のため authenticated は閲覧のみ（書き込みは service_role のみ）
DROP POLICY IF EXISTS "authenticated_all_processed_video_sources" ON processed_video_sources;
DROP POLICY IF EXISTS "authenticated_select_processed_video_sources" ON processed_video_sources;
CREATE POLICY "authenticated_select_processed_video_sources"
    ON processed_video_sources
    FOR SELECT
    TO authenticated
    USING (true);

-- jobs: 認証済み管理者は閲覧と queued 初期状態での投入のみ可（実行・リース・完了記録は service_role のみ）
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
    WITH CHECK (
        status = 'queued'
        AND attempts = 0
        AND lease_token IS NULL
        AND lease_expires_at IS NULL
        AND locked_by IS NULL
        AND locked_at IS NULL
        AND result IS NULL
        AND error IS NULL
    );
