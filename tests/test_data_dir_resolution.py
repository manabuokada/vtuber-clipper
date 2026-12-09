"""data_dir / パス解決（CLI > settings.yaml > config/ フォールバック＋Warning）および下流 CLI 連携のテスト。"""

from __future__ import annotations

from pathlib import Path
import sys
import yaml

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common.settings import BASE_DIR, resolve_data_dir, resolve_data_paths  # noqa: E402
from scripts.discovery import capture_evidence, check_clip_saturation, enrich_candidates, manage_channels  # noqa: E402
from scripts.production import analyze_highlights  # noqa: E402


def test_resolve_data_dir_priority_and_warning(tmp_path: Path, capsys) -> None:
    """CLI --data-dir > settings.yaml (paths.data_dir) > config/ の優先順位と未設定時 Warning を確認する。"""
    # 1. 未設定時は config/ へフォールバックし stderr に Warning を出力
    resolved_default = resolve_data_dir({}, data_dir=None, warn_on_fallback=True)
    assert resolved_default == BASE_DIR / "config"
    captured = capsys.readouterr()
    assert "[Warning]" in captured.err

    # 1b. 空白のみの paths.data_dir も未設定扱いとなり、既定パスへフォールバック＋Warning 出力される
    fallback_cand = tmp_path / "fallback_candidates.yaml"
    resolved_blank = resolve_data_paths(
        {"paths": {"data_dir": "   "}},
        data_dir=None,
        default_candidates_path=fallback_cand,
    )
    assert resolved_blank["candidates_path"] == fallback_cand
    assert "[Warning]" in capsys.readouterr().err

    # 2. settings.yaml の paths.data_dir（絶対パス）が優先され、Warning は出ない
    hub_dir = tmp_path / "data_hub"
    resolved_cfg = resolve_data_dir({"paths": {"data_dir": str(hub_dir)}}, data_dir=None)
    assert resolved_cfg == hub_dir
    assert capsys.readouterr().err == ""

    # 3. settings.yaml の相対パスは BASE_DIR 基準で解決される
    resolved_rel = resolve_data_dir({"paths": {"data_dir": "../example-hub"}}, data_dir=None)
    assert resolved_rel == (BASE_DIR / "../example-hub").resolve()
    assert capsys.readouterr().err == ""

    # 4. CLI --data-dir は settings.yaml より優先される
    cli_dir = tmp_path / "cli_hub"
    resolved_cli = resolve_data_dir({"paths": {"data_dir": str(hub_dir)}}, data_dir=cli_dir)
    assert resolved_cli == cli_dir
    assert capsys.readouterr().err == ""


def test_resolve_data_paths_explicit_overrides_all(tmp_path: Path, capsys) -> None:
    """明示パス指定が CLI --data-dir および settings.yaml より最優先され、Warning が出ないことを確認する。"""
    explicit_ch = tmp_path / "custom_channels.yaml"
    explicit_cand = tmp_path / "custom_candidates.yaml"
    res = resolve_data_paths(
        {"paths": {"data_dir": str(tmp_path / "ignored")}},
        data_dir=tmp_path / "also_ignored",
        channels_path=explicit_ch,
        candidates_path=explicit_cand,
    )
    assert res["channels_path"] == explicit_ch
    assert res["candidates_path"] == explicit_cand
    assert capsys.readouterr().err == ""


def test_manage_channels_cli_uses_settings_data_dir(tmp_path: Path, monkeypatch, capsys) -> None:
    """manage_channels.py が settings.yaml の paths.data_dir 経由でハブ側 YAML を読み書きできることを確認する。"""
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    (hub_dir / "channels.yaml").write_text("version: 1\nchannels: []\n", encoding="utf-8")
    (hub_dir / "candidates.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "candidates": [
                    {
                        "id": "UCtest001",
                        "name": "テストVTuber",
                        "handle": "@test_vt",
                        "channel_url": "https://www.youtube.com/@test_vt",
                        "status": "pending_review",
                        "subscribers": 120,
                    }
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(f"version: 1\npaths:\n  data_dir: {hub_dir}\n", encoding="utf-8")

    # settings.yaml の paths.data_dir 経由で approve が動くこと
    monkeypatch.setattr(
        sys,
        "argv",
        ["manage_channels.py", "approve", "@test_vt", "--settings", str(settings_path)],
    )
    manage_channels.main()
    out = capsys.readouterr().out
    assert "承認しました" in out

    ch_data = yaml.safe_load((hub_dir / "channels.yaml").read_text(encoding="utf-8"))
    cand_data = yaml.safe_load((hub_dir / "candidates.yaml").read_text(encoding="utf-8"))
    assert len(ch_data["channels"]) == 1
    assert ch_data["channels"][0]["id"] == "UCtest001"
    assert cand_data["candidates"] == []


def test_check_clip_saturation_cli_uses_data_dir(tmp_path: Path, monkeypatch) -> None:
    """check_clip_saturation.py で外部検索をモック化し、--data-dir 指定のハブ側 candidates.yaml へ保存されることを確認する。"""
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    cand_path = hub_dir / "candidates.yaml"
    cand_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "candidates": [
                    {"id": "UCtest002", "name": "飽和テスト", "handle": "@sat_vt", "subscribers": 200}
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "version: 1\ndiscovery:\n  max_subscribers: 500\n  min_subscribers: 0\n",
        encoding="utf-8",
    )

    def fake_check_one(cand, threshold):
        cand["clip_saturation"] = {
            "third_party_clip_count": 0,
            "self_clip_count": 0,
            "status": "ok",
            "yt_search_url": "https://www.youtube.com/results?search_query=test",
            "x_search_url": "https://x.com/search?q=test",
        }
        return cand, None

    monkeypatch.setattr(check_clip_saturation, "check_one", fake_check_one)
    monkeypatch.setattr(check_clip_saturation, "LEGACY_UPLOAD_CONFIG_PATH", tmp_path / "missing_upload_config.json")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_clip_saturation.py",
            "--settings",
            str(settings_path),
            "--data-dir",
            str(hub_dir),
            "--no-notify",
        ],
    )
    check_clip_saturation.main()

    updated = yaml.safe_load(cand_path.read_text(encoding="utf-8"))
    assert updated["candidates"][0]["clip_saturation"]["third_party_clip_count"] == 0


def test_capture_evidence_cli_uses_data_dir(tmp_path: Path, monkeypatch) -> None:
    """capture_evidence.py で外部取得をモック化し、--data-dir 指定のハブ側 candidates.yaml へ保存されることを確認する。"""
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    cand_path = hub_dir / "candidates.yaml"
    cand_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "candidates": [
                    {"id": "UCtest003", "name": "証跡テスト", "handle": "@ev_vt", "subscribers": 150}
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text("version: 1\n", encoding="utf-8")

    def fake_capture_one(cand):
        cand["evidence"] = {"description_sha256": "deadbeef" * 8}
        return {
            "channel_name": cand["name"],
            "handle": cand["handle"],
            "description_file": "work/evidence/UCtest003/video_description.txt",
            "description_sha256": "deadbeef" * 8,
            "matched_lines": ["切り抜きOK"],
            "external_guidelines": [],
        }

    monkeypatch.setattr(capture_evidence, "capture_one", fake_capture_one)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture_evidence.py",
            "@ev_vt",
            "--settings",
            str(settings_path),
            "--data-dir",
            str(hub_dir),
        ],
    )
    capture_evidence.main()

    updated = yaml.safe_load(cand_path.read_text(encoding="utf-8"))
    assert updated["candidates"][0]["evidence"]["description_sha256"] == "deadbeef" * 8


def test_enrich_candidates_cli_uses_settings_data_dir(tmp_path: Path, monkeypatch) -> None:
    """enrich_candidates.py で yt-dlp 精査をモック化し、settings.yaml の paths.data_dir 側へ保存されることを確認する。"""
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    cand_path = hub_dir / "candidates.yaml"
    cand_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "candidates": [
                    {"id": "UCtest004", "name": "精査テスト", "has_ja_subs": None, "has_live_chat": None}
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(f"version: 1\npaths:\n  data_dir: {hub_dir}\n", encoding="utf-8")

    def fake_enrich(cands, force=False):
        cands[0]["has_ja_subs"] = True
        cands[0]["has_live_chat"] = True
        cands[0]["enrich_status"] = "ok"
        cands[0]["enriched_at"] = "2026-12-06T00:00:00+09:00"
        return {"target": 1, "enriched": 1, "skipped_unavailable": 0}

    monkeypatch.setattr(enrich_candidates, "enrich_pending_candidates", fake_enrich)
    monkeypatch.setattr(
        sys,
        "argv",
        ["enrich_candidates.py", "--settings", str(settings_path)],
    )
    enrich_candidates.main()

    updated = yaml.safe_load(cand_path.read_text(encoding="utf-8"))
    assert updated["candidates"][0]["has_ja_subs"] is True
    assert updated["candidates"][0]["enrich_status"] == "ok"


def test_manage_channels_approve_rejects_same_file_for_both_stores(tmp_path: Path, capsys) -> None:
    """channels_path と candidates_path に同一ファイルを指定した場合、approve がエラー終了することを確認する。"""
    import pytest

    same_file = tmp_path / "shared.yaml"
    same_file.write_text("version: 1\ncandidates: []\nchannels: []\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        manage_channels.cmd_approve("@test_vt", channels_path=same_file, candidates_path=same_file)
    assert exc.value.code == 1
    assert "同一ファイルは指定できません" in capsys.readouterr().err


def test_analyze_highlights_cli_resolves_channels_path(tmp_path: Path, monkeypatch, capsys) -> None:
    """analyze_highlights.py が --channels > --data-dir > settings.yaml の優先順位で channels.yaml を解決することを確認する。"""
    hub_dir = tmp_path / "hub"
    cli_dir = tmp_path / "cli_hub"
    hub_dir.mkdir()
    cli_dir.mkdir()

    def _write_channels(path: Path, ch_id: str, name: str, handle: str) -> None:
        path.write_text(
            yaml.safe_dump(
                {
                    "version": 1,
                    "channels": [
                        {
                            "id": ch_id,
                            "name": name,
                            "handle": handle,
                            "status": "approved",
                        }
                    ],
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )

    _write_channels(hub_dir / "channels.yaml", "UCsettings", "設定ハブCh", "@settings_ch")
    _write_channels(cli_dir / "channels.yaml", "UCclidir", "CLIハブCh", "@cli_ch")
    explicit_ch = tmp_path / "explicit_channels.yaml"
    _write_channels(explicit_ch, "UCexplicit", "明示Ch", "@explicit_ch")

    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(f"version: 1\npaths:\n  data_dir: {hub_dir}\n", encoding="utf-8")

    seen: list[str] = []

    def fake_process_channel(ch, **kwargs):
        seen.append(ch["id"])
        return {
            "handle": ch["handle"],
            "name": ch["name"],
            "video_id": "dummyVid001",
            "video_url": "https://www.youtube.com/watch?v=dummyVid001",
            "age_days": 1,
            "upload_date": "20261208",
            "output_dir": "work/clips/dummy",
            "has_vtt": False,
            "has_chat": False,
            "peaks": [],
        }

    monkeypatch.setattr(analyze_highlights, "process_channel", fake_process_channel)

    # 1. settings.yaml の paths.data_dir 経由
    monkeypatch.setattr(sys, "argv", ["analyze_highlights.py", "--settings", str(settings_path)])
    analyze_highlights.main()
    assert seen == ["UCsettings"]
    assert capsys.readouterr().err == ""

    # 2. --data-dir が settings.yaml より優先
    seen.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        ["analyze_highlights.py", "--settings", str(settings_path), "--data-dir", str(cli_dir)],
    )
    analyze_highlights.main()
    assert seen == ["UCclidir"]

    # 3. --channels が最優先
    seen.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "analyze_highlights.py",
            "--settings",
            str(settings_path),
            "--data-dir",
            str(cli_dir),
            "--channels",
            str(explicit_ch),
        ],
    )
    analyze_highlights.main()
    assert seen == ["UCexplicit"]
