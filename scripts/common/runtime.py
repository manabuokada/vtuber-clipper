"""実行環境（yt-dlp 実行パス解決・仮想環境管理判定）の共通ヘルパー。"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

BASE_DIR = Path(__file__).resolve().parents[2]


def resolve_ytdlp_executable(
    *,
    python_executable: Path | None = None,
    base_dir: Path | None = None,
    env_path: str | None = None,
) -> str:
    """yt-dlp 実行ファイルのパスを解決する。

    優先順位:
      1. 実行中 Python と同じ bin/ (Windows は Scripts/) 配下の yt-dlp（.venv 管理を優先）
      2. プロジェクト直下 .venv/bin/yt-dlp
      3. 環境変数 PATH 上の yt-dlp（OS パッケージ等のフォールバック）
      4. 見つからない場合はコマンド名 "yt-dlp"
    """
    py_exe = Path(python_executable) if python_executable is not None else Path(sys.executable)
    project_root = Path(base_dir) if base_dir is not None else BASE_DIR
    exe_names = ("yt-dlp.exe", "yt-dlp") if os.name == "nt" else ("yt-dlp",)

    candidates: list[Path] = []
    for name in exe_names:
        candidates.append(py_exe.parent / name)
    for subdir in ("bin", "Scripts"):
        for name in exe_names:
            candidates.append(project_root / ".venv" / subdir / name)

    for cand in candidates:
        if cand.exists() and cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    found = shutil.which("yt-dlp", path=env_path)
    if found:
        return found

    return "yt-dlp"


def is_venv_managed_executable(
    executable_path: str,
    *,
    python_executable: Path | None = None,
    base_dir: Path | None = None,
) -> bool:
    """指定された yt-dlp 実行ファイルがプロジェクト仮想環境（.venv 等）の管理下かを判定する。"""
    raw = str(executable_path or "").strip()
    if not raw:
        return False
    target = Path(raw)
    if not target.is_absolute():
        return False

    try:
        resolved_target = target.resolve()
    except OSError:
        resolved_target = target

    py_exe = Path(python_executable) if python_executable is not None else Path(sys.executable)
    project_root = Path(base_dir) if base_dir is not None else BASE_DIR

    allowed_roots: list[Path] = []
    # プロジェクト .venv 配下
    allowed_roots.append((project_root / ".venv").resolve())
    # 実行中 Python が仮想環境内であれば、その親プレフィックスも許可対象に含める
    if py_exe.parent.name in {"bin", "Scripts"} and py_exe.parent.parent != Path("/usr") and py_exe.parent.parent != Path("/usr/local"):
        try:
            allowed_roots.append(py_exe.parent.parent.resolve())
        except OSError:
            pass

    for root in allowed_roots:
        try:
            resolved_target.relative_to(root)
            return True
        except ValueError:
            continue
    return False
