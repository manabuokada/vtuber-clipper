"""config/settings.yaml による候補探索・競合度チェック設定管理（Issue #16）のユニットテスト。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import settings as st  # noqa: E402
from scripts.discovery import discover_candidates as dc  # noqa: E402


class DiscoverySettingsTest(unittest.TestCase):
    """全体設定ファイルの読み込み・優先順位解決・登録者数フィルタ判定を検証する。"""

    def test_load_settings_falls_back_to_defaults_when_file_missing(self) -> None:
        """設定ファイルが存在しない場合でもデフォルト値で安全に初期化されること。"""
        with tempfile.TemporaryDirectory() as tmp:
            loaded = st.load_settings(Path(tmp) / "missing_settings.yaml")
            self.assertEqual(loaded["discovery"]["mode"], "default")
            self.assertEqual(loaded["discovery"]["max_subscribers"], 50000)
            self.assertEqual(loaded["discovery"]["min_subscribers"], 0)
            self.assertFalse(loaded["discovery"]["allow_unknown_subscribers"])
            self.assertEqual(loaded["saturation"]["threshold"], 10)

    def test_priority_cli_overrides_settings_file_and_defaults(self) -> None:
        """優先順位が CLI 引数 > settings.yaml > デフォルト で解決されること。"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "settings.yaml"
            cfg_path.write_text(
                "version: 1\n"
                "discovery:\n"
                "  mode: micro_debut\n"
                "  max_subscribers: 100\n"
                "  min_subscribers: 10\n"
                "  allow_unknown_subscribers: false\n"
                "  require_strong_welcome: true\n"
                "  extra_exclude_keywords:\n"
                "    - 歌枠専門\n"
                "saturation:\n"
                "  threshold: 5\n",
                encoding="utf-8",
            )
            loaded = st.load_settings(cfg_path)

            # CLI 未指定時は settings.yaml の値が採用されること
            from_file = st.resolve_discovery_config(loaded)
            self.assertEqual(from_file["mode"], "micro_debut")
            self.assertEqual(from_file["max_subscribers"], 100)
            self.assertEqual(from_file["min_subscribers"], 10)
            self.assertFalse(from_file["allow_unknown_subscribers"])
            self.assertTrue(from_file["require_strong_welcome"])
            self.assertEqual(from_file["extra_exclude_keywords"], ["歌枠専門"])

            # CLI で明示した項目だけが settings.yaml を上書きすること
            from_cli = st.resolve_discovery_config(
                loaded,
                max_subscribers=500,
                require_strong_welcome=False,
                allow_unknown_subscribers=True,
            )
            self.assertEqual(from_cli["mode"], "micro_debut")
            self.assertEqual(from_cli["max_subscribers"], 500)
            self.assertFalse(from_cli["require_strong_welcome"])
            self.assertTrue(from_cli["allow_unknown_subscribers"])

            # saturation で未指定の登録者数上限・下限は discovery から自動継承されること
            sat = st.resolve_saturation_config(loaded)
            self.assertEqual(sat["threshold"], 5)
            self.assertEqual(sat["max_subscribers"], 100)
            self.assertEqual(sat["min_subscribers"], 10)
            self.assertFalse(sat["allow_unknown_subscribers"])

            # saturation に CLI 指定した場合は CLI が最優先されること
            sat_cli = st.resolve_saturation_config(loaded, threshold=20, max_subscribers=300)
            self.assertEqual(sat_cli["threshold"], 20)
            self.assertEqual(sat_cli["max_subscribers"], 300)

    def test_matches_subscriber_bounds_edge_cases(self) -> None:
        """登録者数の境界値（上限・下限・非公開 null）のフィルタ判定が正確であること。"""
        # 上限 100 / 下限 0 / 非公開除外
        self.assertTrue(st.matches_subscriber_bounds(0, max_subscribers=100, min_subscribers=0))
        self.assertTrue(st.matches_subscriber_bounds(100, max_subscribers=100, min_subscribers=0))
        self.assertFalse(st.matches_subscriber_bounds(101, max_subscribers=100, min_subscribers=0))
        self.assertFalse(
            st.matches_subscriber_bounds(None, max_subscribers=100, min_subscribers=0, allow_unknown_subscribers=False)
        )
        # 非公開許可フラグを true にした場合は null でも通過すること
        self.assertTrue(
            st.matches_subscriber_bounds(None, max_subscribers=100, min_subscribers=0, allow_unknown_subscribers=True)
        )
        # 下限チェックが機能すること
        self.assertFalse(st.matches_subscriber_bounds(9, max_subscribers=100, min_subscribers=10))
        self.assertTrue(st.matches_subscriber_bounds(10, max_subscribers=100, min_subscribers=10))

    def test_build_exclude_pattern_appends_extra_keywords(self) -> None:
        """設定ファイルの追加除外キーワードが正規表現へ安全に結合されること。"""
        pat = dc.build_exclude_pattern(["ASMR専業", "テスト(除外)"])
        # 既存の除外語も引き続き一致すること
        self.assertIsNotNone(pat.search("ホロライブ 切り抜き"))
        # 追加キーワード（括弧などの記号含む）もリテラル一致すること
        self.assertIsNotNone(pat.search("新人VTuber ASMR専業チャンネル"))
        self.assertIsNotNone(pat.search("タイトル テスト(除外)"))
        self.assertIsNone(pat.search("個人勢VTuber 初配信雑談"))


if __name__ == "__main__":
    unittest.main()
