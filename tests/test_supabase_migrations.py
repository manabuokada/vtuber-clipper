"""supabase/migrations/ の全マイグレーションを横断検証するテスト（0003+ 追加時も自動追従）。"""

from __future__ import annotations

from pathlib import Path
import re
import tomllib

ROOT_DIR = Path(__file__).resolve().parents[1]
SUPABASE_CONFIG_TOML = ROOT_DIR / "supabase" / "config.toml"
MIGRATIONS_DIR = ROOT_DIR / "supabase" / "migrations"

MIGRATION_FILENAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:public\.)?([a-z_][a-z0-9_]*)\b",
    re.I,
)

INITIAL_TABLES = (
    "channels",
    "candidates",
    "evidences",
    "processed_videos",
    "processed_video_sources",
    "jobs",
)

# 新規マイグレーションを追加したら、ここへ登録したうえで対応する制約テストを追加する
EXPECTED_MIGRATIONS = (
    "0001_initial_schema.sql",
    "0002_supabase_rls.sql",
)


def _load_all_migrations() -> list[tuple[Path, str]]:
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert files, f"No migration SQL files found in {MIGRATIONS_DIR}"
    return [(p, p.read_text(encoding="utf-8")) for p in files]


def test_migration_filenames_and_vendor_separation() -> None:
    """連番命名規約・テスト未登録の新規マイグレーション検知・非 RLS ファイルのベンダー中立性を検証する。"""
    migrations = _load_all_migrations()
    actual_names = tuple(p.name for p, _ in migrations)
    assert actual_names == EXPECTED_MIGRATIONS, (
        "テスト未登録のマイグレーションが追加または削除されました。"
        f"EXPECTED_MIGRATIONS を更新し、新規マイグレーションの制約テストを追加してください: actual={actual_names}"
    )

    seen_prefixes: set[str] = set()

    for path, sql in migrations:
        match = MIGRATION_FILENAME_RE.match(path.name)
        assert match, f"マイグレーションファイル名が規約 (NNNN_name.sql) に一致しません: {path.name}"
        prefix = match.group(1)
        assert prefix not in seen_prefixes, f"マイグレーション番号が重複しています: {prefix}"
        seen_prefixes.add(prefix)

        # RLS 専用ファイル（*_rls*.sql）には Supabase 固有ロールを許可、それ以外は純粋 Postgres DDL を維持
        if "rls" not in path.name:
            assert "TO authenticated" not in sql, f"{path.name} に Supabase 固有の TO authenticated が含まれています"
            assert "auth.uid()" not in sql, f"{path.name} に Supabase 固有の auth.uid() が含まれています"
            assert "ROW LEVEL SECURITY" not in sql, f"{path.name} に RLS 定義が混入しています（*_rls.sql へ分離してください）"


def test_all_created_tables_have_rls_and_revoke_anon() -> None:
    """0001〜最新マイグレーションで作成された全テーブルに RLS 有効化と anon 拒否が設定されていることを検証する。"""
    migrations = _load_all_migrations()
    combined_sql = "\n".join(sql for _, sql in migrations)

    created_tables: set[str] = set()
    for _, sql in migrations:
        for m in CREATE_TABLE_RE.finditer(sql):
            created_tables.add(m.group(1).lower())

    for required in INITIAL_TABLES:
        assert required in created_tables, f"必須初期テーブル {required} がマイグレーションに存在しません"

    for table in sorted(created_tables):
        assert re.search(
            rf"ALTER\s+TABLE\s+(?:public\.)?{table}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY\s*;",
            combined_sql,
            re.I,
        ), f"テーブル {table} に ENABLE ROW LEVEL SECURITY が設定されていません"
        assert re.search(
            rf"REVOKE\s+ALL\s+ON\s+TABLE\s+(?:public\.)?{table}\s+FROM\s+anon\s*;",
            combined_sql,
            re.I,
        ), f"テーブル {table} に REVOKE ALL ... FROM anon が設定されていません"

    # どのマイグレーションにも anon 向けポリシーが存在しないこと
    assert re.search(r"\bTO\s+anon\b", combined_sql, re.I) is None


def test_initial_schema_key_constraints_and_evidence_append_only() -> None:
    """重要制約（UUID PK 統一・ENUM・channels 重み/状態・candidates 一意性・evidences 追記専用・jobs リース列）を検証する。"""
    migrations = _load_all_migrations()
    combined_sql = "\n".join(sql for _, sql in migrations)

    # 全 5 テーブルで UUID サロゲート主キーを採用
    assert combined_sql.count("id UUID PRIMARY KEY DEFAULT gen_random_uuid()") == len(INITIAL_TABLES)

    # ENUM 型定義
    for enum_name in (
        "channel_status",
        "weight_mode",
        "candidate_status",
        "processed_video_status",
        "job_type",
        "job_status",
    ):
        assert f"CREATE TYPE {enum_name} AS ENUM" in combined_sql

    # processed_videos / processed_video_sources (N:N)
    assert "uploaded_video_id VARCHAR(64) UNIQUE" in combined_sql
    assert "UNIQUE (processed_video_id, source_video_id)" in combined_sql

    # channels: status / priority_weight / weight_mode
    assert "'approved', 'paused', 'archived'" in combined_sql
    assert "priority_weight INTEGER NOT NULL DEFAULT 50" in combined_sql
    assert "'manual', 'auto'" in combined_sql

    # candidates: channel_id UNIQUE（再取り込み冪等）
    assert "channel_id VARCHAR(64) NOT NULL UNIQUE" in combined_sql

    # evidences: storage_path UNIQUE / sha256 CHAR(64) / 追記専用（UPDATE・DELETE・ALL ポリシーなし）
    assert "storage_path TEXT NOT NULL UNIQUE" in combined_sql
    assert "sha256 CHAR(64) NOT NULL CHECK (char_length(sha256) = 64)" in combined_sql
    assert re.search(r"ON\s+evidences\s+FOR\s+(?:UPDATE|DELETE|ALL)\b", combined_sql, re.I) is None

    # jobs: 6種別 + リース列
    for job_type in ("fetch_video", "analyze", "render_short", "upload", "capture_evidence", "cleanup"):
        assert f"'{job_type}'" in combined_sql
    assert "lease_token UUID" in combined_sql
    assert "lease_expires_at TIMESTAMPTZ" in combined_sql


def test_supabase_config_disables_signup() -> None:
    """supabase/config.toml で新規サインアップが無効化（enable_signup = false）されていることを検証する。"""
    assert SUPABASE_CONFIG_TOML.exists(), f"Missing {SUPABASE_CONFIG_TOML}"
    cfg = tomllib.loads(SUPABASE_CONFIG_TOML.read_text(encoding="utf-8"))
    assert cfg.get("auth", {}).get("enable_signup") is False
