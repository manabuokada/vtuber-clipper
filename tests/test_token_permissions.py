"""upload_youtube.py の token.json / client_secret.json 権限保護テスト。"""

from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.publish.upload_youtube import (  # noqa: E402
    enforce_token_permissions,
    save_token_secure,
    warn_if_permissive_secret,
)


@pytest.mark.skipif(os.name != "posix", reason="POSIX 権限チェックは POSIX 環境のみ対象")
def test_save_token_secure_sets_0600_for_new_and_existing(tmp_path: Path) -> None:
    """新規保存時および既存 0o644 ファイル上書き時に token.json が 0o600 になることを確認する。"""
    token_path = tmp_path / "token.json"
    save_token_secure(token_path, '{"token": "dummy"}')
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert token_path.read_text(encoding="utf-8") == '{"token": "dummy"}'

    # 既存ファイルの権限が緩められていても再保存時に 0o600 へ戻る
    os.chmod(token_path, 0o644)
    save_token_secure(token_path, '{"token": "updated"}')
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert token_path.read_text(encoding="utf-8") == '{"token": "updated"}'


@pytest.mark.skipif(os.name != "posix", reason="POSIX 権限チェックは POSIX 環境のみ対象")
def test_enforce_token_permissions_tightens_permissive_file(tmp_path: Path) -> None:
    """既存 token.json の権限が 0o644 の場合に 0o600 へ補正されることを確認する。"""
    token_path = tmp_path / "token.json"
    token_path.write_text('{"token": "dummy"}', encoding="utf-8")
    os.chmod(token_path, 0o644)

    enforce_token_permissions(token_path)
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX 権限チェックは POSIX 環境のみ対象")
def test_warn_if_permissive_secret_outputs_warning_only_when_permissive(tmp_path: Path, capsys) -> None:
    """client_secret.json が 0o644 のとき stderr に Warning が出て、0o600 のときは無警告であることを確認する。"""
    secret_path = tmp_path / "client_secret.json"
    secret_path.write_text('{"installed": {}}', encoding="utf-8")

    os.chmod(secret_path, 0o644)
    warn_if_permissive_secret(secret_path)
    assert "[Warning]" in capsys.readouterr().err

    os.chmod(secret_path, 0o600)
    warn_if_permissive_secret(secret_path)
    assert capsys.readouterr().err == ""
