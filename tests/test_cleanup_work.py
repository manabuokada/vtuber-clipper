"""scripts/maintenance/cleanup_work.py の保護判定・削除範囲制限・CLI 動作のユニットテスト。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.maintenance import cleanup_work  # noqa: E402


def _touch_with_mtime(path: Path, content: bytes, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


def test_protected_dir_and_enclosing_dir_rejected(tmp_path: Path, monkeypatch) -> None:
    """保護ディレクトリ自身・配下・内包する親ディレクトリのいずれも拒否されることを確認する。"""
    protected = tmp_path / "work" / "evidence"
    protected.mkdir(parents=True)
    clips_dir = tmp_path / "work" / "clips"
    clips_dir.mkdir(parents=True)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", (protected.resolve(),))
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    # 保護ディレクトリ自身
    with pytest.raises(ValueError, match="保護対象"):
        cleanup_work.collect_candidates(protected, allow_outside=True)

    # 保護ディレクトリ配下
    sub = protected / "ch01"
    sub.mkdir()
    with pytest.raises(ValueError, match="保護対象"):
        cleanup_work.collect_candidates(sub, allow_outside=True)

    # 保護ディレクトリを内包する親ディレクトリ（work/）
    with pytest.raises(ValueError, match="保護対象"):
        cleanup_work.collect_candidates(tmp_path / "work", allow_outside=True)


def test_outside_default_target_requires_allow_outside(tmp_path: Path, monkeypatch) -> None:
    """既定ディレクトリ外は --allow-outside 未指定で拒否され、指定時のみ許可されることを確認する。"""
    clips_dir = tmp_path / "work" / "clips"
    outside_dir = tmp_path / "other"
    clips_dir.mkdir(parents=True)
    outside_dir.mkdir(parents=True)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    with pytest.raises(ValueError, match="--allow-outside"):
        cleanup_work.collect_candidates(outside_dir, allow_outside=False)

    assert cleanup_work.collect_candidates(outside_dir, allow_outside=True) == []


def test_default_excludes_sources_and_whitelist_and_symlink(tmp_path: Path, monkeypatch) -> None:
    """既定では中間ファイル・確認画像のみ対象となり、素材・成果物・ホワイトリスト外・symlink は除外される。"""
    clips_dir = tmp_path / "work" / "clips"
    now = 1_700_000_000.0
    old_mtime = now - 3600.0

    _touch_with_mtime(clips_dir / "part_01.mp4", b"a" * 10, old_mtime)
    _touch_with_mtime(clips_dir / "joined_xfade.mp4", b"b" * 10, old_mtime)
    _touch_with_mtime(clips_dir / "verify_01.jpg", b"c" * 10, old_mtime)
    _touch_with_mtime(clips_dir / "layout_probe.jpg", b"d" * 10, old_mtime)
    _touch_with_mtime(clips_dir / "raw_clip.mp4", b"e" * 10, old_mtime)
    _touch_with_mtime(clips_dir / "edited_shorts.mp4", b"f" * 10, old_mtime)
    # ホワイトリスト外
    _touch_with_mtime(clips_dir / "metadata.json", b"{}", old_mtime)
    _touch_with_mtime(clips_dir / "highlights.json", b"{}", old_mtime)
    _touch_with_mtime(clips_dir / "sub.ass", b"ass", old_mtime)
    _touch_with_mtime(clips_dir / "sub.vtt", b"vtt", old_mtime)
    _touch_with_mtime(clips_dir / "channels.yaml", b"v: 1", old_mtime)

    # シンボリックリンク
    link_target = _touch_with_mtime(tmp_path / "outside.mp4", b"z" * 10, old_mtime)
    (clips_dir / "part_symlink.mp4").symlink_to(link_target)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    # 既定（include_sources=False）
    cands_default = cleanup_work.collect_candidates(clips_dir, now=now)
    names_default = {c.path.name for c in cands_default}
    assert names_default == {"part_01.mp4", "joined_xfade.mp4", "verify_01.jpg", "layout_probe.jpg"}

    # --include-sources 指定時は素材・成果物も含まれる（ホワイトリスト外・symlink は依然除外）
    cands_full = cleanup_work.collect_candidates(clips_dir, include_sources=True, now=now)
    names_full = {c.path.name for c in cands_full}
    assert names_full == {
        "part_01.mp4",
        "joined_xfade.mp4",
        "verify_01.jpg",
        "layout_probe.jpg",
        "raw_clip.mp4",
        "edited_shorts.mp4",
    }


def test_min_age_seconds_and_older_than_days(tmp_path: Path, monkeypatch) -> None:
    """直近更新ファイル（60秒以内）のスキップと --older-than 経過日数フィルタを確認する。"""
    clips_dir = tmp_path / "work" / "clips"
    now = 1_700_000_000.0

    _touch_with_mtime(clips_dir / "part_recent.mp4", b"1", now - 30.0)          # 30秒前 -> スキップ
    _touch_with_mtime(clips_dir / "part_1day.mp4", b"2", now - 86400.0)         # 1日前
    _touch_with_mtime(clips_dir / "part_10days.mp4", b"3", now - 10 * 86400.0)  # 10日前

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    cands_min_age = cleanup_work.collect_candidates(clips_dir, now=now)
    assert {c.path.name for c in cands_min_age} == {"part_1day.mp4", "part_10days.mp4"}

    cands_older = cleanup_work.collect_candidates(clips_dir, older_than_days=7.0, now=now)
    assert {c.path.name for c in cands_older} == {"part_10days.mp4"}


def test_stat_file_not_found_is_skipped(tmp_path: Path, monkeypatch) -> None:
    """rglob と stat の間にファイルが消えた場合でもクラッシュせずスキップされることを確認する。"""
    clips_dir = tmp_path / "work" / "clips"
    now = 1_700_000_000.0
    vanishing = _touch_with_mtime(clips_dir / "part_vanish.mp4", b"1", now - 3600.0)
    remaining = _touch_with_mtime(clips_dir / "part_keep.mp4", b"2", now - 3600.0)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    orig_stat = Path.stat
    vanishing_name = vanishing.name

    def flaky_stat(self: Path, *args, **kwargs):
        if self.name == vanishing_name and kwargs.get("follow_symlinks", True):
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)

    cands = cleanup_work.collect_candidates(clips_dir, now=now)
    assert [c.path.name for c in cands] == [remaining.name]


def test_cli_dry_run_and_apply_with_yes(tmp_path: Path, monkeypatch, capsys) -> None:
    """デフォルトは dry-run で削除せず、--apply --yes 指定時のみ実削除されることを確認する。"""
    clips_dir = tmp_path / "work" / "clips"
    old_mtime = 1_700_000_000.0
    target_file = _touch_with_mtime(clips_dir / "part_01.mp4", b"1234", old_mtime)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    # 1. dry-run: ファイルは残る
    monkeypatch.setattr(sys, "argv", ["cleanup_work.py", "--target", str(clips_dir)])
    cleanup_work.main()
    assert target_file.exists()
    assert "DRY RUN" in capsys.readouterr().out

    # 2. --apply（非対話で --yes なし）: エラー終了しファイルは残る
    monkeypatch.setattr(sys, "argv", ["cleanup_work.py", "--target", str(clips_dir), "--apply"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit) as exc:
        cleanup_work.main()
    assert exc.value.code == 1
    assert target_file.exists()
    assert "--yes" in capsys.readouterr().err

    # 3. --apply --yes: 実削除される
    monkeypatch.setattr(sys, "argv", ["cleanup_work.py", "--target", str(clips_dir), "--apply", "--yes"])
    cleanup_work.main()
    assert not target_file.exists()
    assert "削除完了: 1 件" in capsys.readouterr().out


def test_delete_candidates_skips_modified_file(tmp_path: Path, monkeypatch) -> None:
    """収集後に更新（mtime または size 変化）されたファイルは delete_candidates() でスキップされることを確認する。"""
    clips_dir = tmp_path / "work" / "clips"
    now = 1_700_000_000.0
    target_file = _touch_with_mtime(clips_dir / "part_01.mp4", b"old", now - 3600.0)

    monkeypatch.setattr(cleanup_work, "PROTECTED_DIRS", ())
    monkeypatch.setattr(cleanup_work, "DEFAULT_TARGET_DIR", clips_dir.resolve())

    cands = cleanup_work.collect_candidates(clips_dir, now=now)
    assert len(cands) == 1

    # 確認待機中に別プロセスがファイルを再生成・上書きした状況を模擬
    _touch_with_mtime(target_file, b"new-content", now - 5.0)

    deleted, freed, errors = cleanup_work.delete_candidates(cands)
    assert deleted == 0
    assert freed == 0
    assert errors == []
    assert target_file.exists()
