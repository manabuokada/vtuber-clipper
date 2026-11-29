"""著作権フリーのダミー映像による Shorts 生成パイプライン E2E スモークテスト（Issue #2）。"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.production import build_shorts as bs  # noqa: E402
from scripts.production import generate_assets as ga  # noqa: E402


@pytest.mark.e2e
def test_e2e_dummy_shorts_generation_and_ffprobe_specs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ffmpeg ダミー映像から generate_assets -> build_shorts を実行し、1080x1920/H.264/yuv420p/AAC 48kHz が生成されること。"""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg / ffprobe が未インストールのため E2E スモークテストをスキップ")

    # 1) 一時アセットディレクトリへ共通 PNG・SE・BGM 素材を生成（リポジトリ内 work/assets を汚さない）
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ga, "ASSETS", assets_dir)
    monkeypatch.setattr(bs, "ASSETS", assets_dir)

    ga.make_frame_overlay()
    ga.make_speedlines()
    ga.make_red_vignette()
    ga.make_sfx()
    # テスト高速化のため軽量な 2 秒 48kHz ステレオ BGM WAV を生成（形式は本番と同一）
    ga.write_wav(assets_dir / "bgm_comedic.wav", [0.05] * (48000 * 2))

    # 2) 著作権フリーのテスト信号動画（1280x720 30fps + 440Hz サイン波 48kHz, 3.5秒）を生成
    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out"
    src_dir.mkdir(parents=True, exist_ok=True)
    raw_mp4 = src_dir / "dummy_input.mp4"

    gen_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1280x720:rate=30:duration=3.5",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=3.5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(raw_mp4),
        "-loglevel",
        "error",
    ]
    proc = subprocess.run(gen_cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"dummy video generation failed: {proc.stderr}"

    # 3) 最小 shorts_spec.yaml を作成して build_from_spec を実行
    spec = {
        "title": "CI E2E スモークテスト",
        "top_title_1": "E2E テスト見出し1",
        "top_title_2": "E2E テスト見出し2",
        "credit": "元配信：サンプルVTuber（@sample_vtuber）",
        "src_dir": str(src_dir),
        "out_dir": str(out_dir),
        "output_name": "edited_shorts.mp4",
        "speed": 1.05,
        "transition_sec": 0.14,
        "layout": {
            "upper_crop": "1280:720:0:0",
            "face_crop": "640:480:320:120",
            "face_zoom_crop": "520:390:380:160",
        },
        "segments": [
            {
                "src": "dummy_input.mp4",
                "start": 0.0,
                "end": 3.0,
                "punch_orig": 1.5,
                "badge": "① テスト区間",
                "tsukkomi": "ツッコミ確認",
                "chat": ["リスナー", "テストコメント"],
                "subs": [
                    [0.2, 1.4, "Main", "ダミー映像の字幕テスト"],
                    [1.5, 2.8, "Impact", "オチ字幕テスト！"],
                ],
            }
        ],
    }
    spec_path = tmp_path / "shorts_spec.yaml"
    spec_path.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")

    out_mp4 = bs.build_from_spec(spec_path, keep_intermediates=False)
    assert out_mp4.exists() and out_mp4.stat().st_size > 0

    # 4) ffprobe で出力仕様（1080x1920 / H.264 / yuv420p / AAC 48kHz）を検証
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out_mp4)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert probe.returncode == 0, f"ffprobe failed: {probe.stderr}"
    streams = json.loads(probe.stdout).get("streams") or []

    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    assert len(video_streams) == 1
    assert len(audio_streams) == 1

    v = video_streams[0]
    a = audio_streams[0]
    assert v["width"] == 1080
    assert v["height"] == 1920
    assert v["codec_name"] == "h264"
    assert v["pix_fmt"] == "yuv420p"
    assert a["codec_name"] == "aac"
    assert str(a["sample_rate"]) == "48000"
