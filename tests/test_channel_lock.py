"""upload_youtube.py のチャンネルロック検証（未ロック拒否・不一致停止・ロック保存）のテスト。"""

from __future__ import annotations

import json
from pathlib import Path
import shlex
import sys
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.publish import upload_youtube  # noqa: E402


class _FakeYoutube:
    """channels().list().execute() のみ返す最小限のモック YouTube クライアント。"""

    def __init__(self, channel_id: str, title: str) -> None:
        self._resp = {"items": [{"id": channel_id, "snippet": {"title": title}}]}

    def channels(self):
        return self

    def list(self, **_kwargs):
        return self

    def execute(self):
        return self._resp


def test_check_channel_lock_rejects_when_config_missing(tmp_path: Path, monkeypatch, capsys) -> None:
    """upload_config.json が存在しない未ロック時は停止し、--auth-and-lock の対処法を案内することを確認する。"""
    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", tmp_path / "upload_config.json")
    yt = _FakeYoutube("UC_TARGET", "テストチャンネル")

    with pytest.raises(SystemExit) as exc:
        upload_youtube.check_channel_lock(yt, lock_channel=False)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "[誤爆防止停止]" in err
    assert "--auth-and-lock" in err


def test_check_channel_lock_rejects_when_allowed_id_empty(tmp_path: Path, monkeypatch, capsys) -> None:
    """allowed_channel_id が空・空白のみの未ロック時も停止し、対処法を案内することを確認する。"""
    cfg_path = tmp_path / "upload_config.json"
    cfg_path.write_text(json.dumps({"allowed_channel_id": "   "}), encoding="utf-8")
    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", cfg_path)
    yt = _FakeYoutube("UC_TARGET", "テストチャンネル")

    with pytest.raises(SystemExit) as exc:
        upload_youtube.check_channel_lock(yt, lock_channel=False)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "[誤爆防止停止]" in err
    assert "--auth-and-lock" in err


def test_check_channel_lock_rejects_on_mismatch_with_fix_guide(tmp_path: Path, monkeypatch, capsys) -> None:
    """認証チャンネルがロック済み ID と一致しない場合に停止し、再認証・変更の対処法を案内することを確認する。"""
    cfg_path = tmp_path / "upload_config.json"
    cfg_path.write_text(
        json.dumps({"allowed_channel_id": "UC_ALLOWED", "allowed_channel_title": "本命チャンネル"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", cfg_path)
    yt = _FakeYoutube("UC_OTHER", "別チャンネル")

    custom_token = tmp_path / "custom_token.json"
    with pytest.raises(SystemExit) as exc:
        upload_youtube.check_channel_lock(yt, lock_channel=False, token_path=custom_token)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "[誤爆防止停止]" in err
    assert str(custom_token) in err
    assert f"--auth-and-lock --token {shlex.quote(str(custom_token))}" in err


def test_check_channel_lock_allows_matching_and_saves_when_locking(tmp_path: Path, monkeypatch) -> None:
    """--auth-and-lock でロックを保存でき、一致するチャンネルでの通常確認が通過することを確認する。"""
    cfg_path = tmp_path / "upload_config.json"
    monkeypatch.setattr(upload_youtube, "CONFIG_PATH", cfg_path)
    yt = _FakeYoutube("UC_ALLOWED", "本命チャンネル")

    ch_id, ch_title = upload_youtube.check_channel_lock(yt, lock_channel=True)
    assert (ch_id, ch_title) == ("UC_ALLOWED", "本命チャンネル")
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["allowed_channel_id"] == "UC_ALLOWED"

    # ロック済み一致時は正常通過
    assert upload_youtube.check_channel_lock(yt, lock_channel=False) == ("UC_ALLOWED", "本命チャンネル")
