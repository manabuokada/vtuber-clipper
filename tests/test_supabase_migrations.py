"""supabase/migrations/ のスキーマ定義・RLS ポリシー・分離方針を検証するテスト。"""

from __future__ import annotations

from pathlib import Path
import re

ROOT_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = ROOT_DIR / "supabase" / "migrations"
SCHEMA_SQL = MIGRATIONS_DIR / "0001_initial_schema.sql"
RLS_SQL = MIGRATIONS_DIR / "0002_supabase_rls.sql"

EXPECTED_TABLES = (
    "channels",
    "candidates",
    "evidences",
    "processed_videos",
    "jobs",
)


def test_migration_files_exist_and_separated() -> None:
    """純粋 Postgres DDL と Supabase RLS 定義が 2 ファイルに分離されていることを確認する。"""
    assert SCHEMA_SQL.exists(), f"Missing {SCHEMA_SQL}"
    assert RLS_SQL.exists(), f"Missing {RLS_SQL}"

    schema_text = SCHEMA_SQL.read_text(encoding="utf-8")
    # 0001 には Supabase 固有ロールや auth.uid() を含めない（ベンダー中立）
    assert "TO authenticated" not in schema_text
    assert "auth.uid()" not in schema_text
    assert "ROW LEVEL SECURITY" not in schema_text


def test_initial_schema_defines_all_tables_and_key_constraints() -> None:
    """主要 5 テーブルと重要制約（channels 重み/状態・candidates 一意性・evidences SHA-256・jobs 種別）を検証する。"""
    sql = SCHEMA_SQL.read_text(encoding="utf-8")

    for table in EXPECTED_TABLES:
        assert re.search(rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{table}\b", sql, re.I), (
            f"Table {table} not defined in {SCHEMA_SQL.name}"
        )

    # channels: status / priority_weight / weight_mode
    assert "'approved', 'paused', 'archived'" in sql
    assert "priority_weight INTEGER NOT NULL DEFAULT 50" in sql
    assert "'manual', 'auto'" in sql

    # candidates: channel_id PRIMARY KEY（再取り込み冪等）
    assert "channel_id TEXT PRIMARY KEY" in sql

    # evidences: storage_path UNIQUE / sha256 64文字制約
    assert "storage_path TEXT NOT NULL UNIQUE" in sql
    assert "char_length(sha256) = 64" in sql

    # jobs: 6種別 + リース列
    for job_type in ("fetch_video", "analyze", "render_short", "upload", "capture_evidence", "cleanup"):
        assert f"'{job_type}'" in sql
    assert "lease_token UUID" in sql
    assert "lease_expires_at TIMESTAMPTZ" in sql


def test_rls_enabled_for_all_tables_and_anon_revoked() -> None:
    """全 5 テーブルで RLS が有効化され、anon が拒否され、evidences が追記専用であることを検証する。"""
    sql = RLS_SQL.read_text(encoding="utf-8")

    for table in EXPECTED_TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"REVOKE ALL ON TABLE {table} FROM anon;" in sql

    # anon 向けポリシーが存在しないこと
    assert re.search(r"\bTO\s+anon\b", sql, re.I) is None

    # evidences は追記専用（UPDATE / DELETE ポリシーを持たない）
    assert "FOR UPDATE\n    TO authenticated" not in sql
    assert "FOR DELETE\n    TO authenticated" not in sql
    assert 'ON evidences\n    FOR ALL' not in sql
