"""静的構文チェック・CLI --help 起動確認・examples/*.yaml 検証のスモークテスト（Issue #2）。"""

from __future__ import annotations

from pathlib import Path
import py_compile
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common.settings import load_settings  # noqa: E402

SCRIPTS_DIR = ROOT / "scripts"
EXAMPLES_DIR = ROOT / "examples"


def _discover_python_scripts() -> list[Path]:
    """scripts/ 配下の全 Python ファイルを取得する。"""
    return sorted(p for p in SCRIPTS_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def _discover_cli_scripts() -> list[Path]:
    """argparse を使用する全 CLI スクリプトを取得する。"""
    cli_files: list[Path] = []
    for path in _discover_python_scripts():
        text = path.read_text(encoding="utf-8")
        if "argparse" in text and 'if __name__ == "__main__":' in text:
            cli_files.append(path)
    return cli_files


@pytest.mark.parametrize("script_path", _discover_python_scripts(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_all_python_scripts_compile(script_path: Path, tmp_path: Path) -> None:
    """scripts/ 配下の全 Python ファイルが構文エラーなくコンパイルできること。"""
    compiled_cfile = tmp_path / f"{script_path.stem}.pyc"
    py_compile.compile(str(script_path), cfile=str(compiled_cfile), doraise=True)
    assert compiled_cfile.exists()


@pytest.mark.parametrize("cli_path", _discover_cli_scripts(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_all_cli_scripts_show_help(cli_path: Path) -> None:
    """全 CLI スクリプトがローカル config や認証情報なしで --help 起動できること。"""
    proc = subprocess.run(
        [sys.executable, str(cli_path), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"{cli_path.name} --help failed:\n{proc.stderr}"
    assert "usage:" in proc.stdout.lower()


def test_example_yaml_files_parse_and_have_required_keys() -> None:
    """examples/*.yaml がすべて正常にパースでき、必須キー構造を満たしていること。"""
    yaml_files = sorted(EXAMPLES_DIR.glob("*.yaml"))
    assert len(yaml_files) >= 3

    # channels.example.yaml の検証
    channels_data = yaml.safe_load((EXAMPLES_DIR / "channels.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(channels_data, dict)
    assert "channels" in channels_data and isinstance(channels_data["channels"], list)
    assert len(channels_data["channels"]) >= 1
    first_ch = channels_data["channels"][0]
    for key in ("id", "name", "handle", "channel_url", "status"):
        assert key in first_ch

    # settings.example.yaml の検証（load_settings でのデフォルトマージ含む）
    settings_path = EXAMPLES_DIR / "settings.example.yaml"
    raw_settings = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert isinstance(raw_settings, dict)
    for section in ("discovery", "saturation", "metadata", "contact", "notifications"):
        assert section in raw_settings
    loaded = load_settings(settings_path)
    assert loaded["discovery"]["max_subscribers"] > 0
    assert loaded["metadata"]["max_tags_total_chars"] == 500

    # shorts_spec.example.yaml の検証
    spec_data = yaml.safe_load((EXAMPLES_DIR / "shorts_spec.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(spec_data, dict)
    for key in ("title", "src_dir", "out_dir", "layout", "segments"):
        assert key in spec_data
    assert isinstance(spec_data["segments"], list) and len(spec_data["segments"]) >= 1
