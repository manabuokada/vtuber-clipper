"""discover_newcomers.yml の並行実行保護（concurrency）および push リトライ構成を検証するテスト。"""

from __future__ import annotations

from pathlib import Path
import yaml

WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "discover_newcomers.yml"


def test_discover_newcomers_workflow_has_non_cancelling_concurrency() -> None:
    """schedule と workflow_dispatch の重なりをキャンセルせず直列化する concurrency 設定を検証する。"""
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    concurrency = data.get("concurrency")
    assert isinstance(concurrency, dict)
    assert concurrency.get("group") == "discover-newcomers-data-hub"
    assert concurrency.get("cancel-in-progress") is False
    assert concurrency.get("queue") == "max"


def test_discover_newcomers_workflow_push_step_retries_and_fails_loudly() -> None:
    """データハブ push ステップが競合時に rebase リトライし、失敗時に非 0 終了することを確認する。"""
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = data["jobs"]["discover"]["steps"]
    push_steps = [s for s in steps if s.get("name") == "Push updated candidates to private data hub"]
    assert len(push_steps) == 1
    run_script = push_steps[0]["run"]
    assert "git pull --rebase" in run_script
    assert "git rebase --abort" in run_script
    assert "exit 1" in run_script
