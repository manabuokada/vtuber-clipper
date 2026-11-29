"""YouTube メタデータ・タグ自動生成とバリデーション（Issue #18）のユニットテスト。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import settings as st  # noqa: E402
from scripts.discovery import manage_channels as mc  # noqa: E402
from scripts.publish import metadata_utils as mu  # noqa: E402


SAMPLE_CHANNEL = {
    "id": "UC_SAMPLE_00000000000000",
    "name": "サンプルVTuber",
    "handle": "@sample_vtuber",
    "channel_url": "https://www.youtube.com/channel/UC_SAMPLE_00000000000000",
    "clip_tag": "#サンプル切り抜き",
    "default_tags": ["サンプルVTuber", "SampleVTuber"],
    "category_tags": ["雑談", "個人勢"],
}


class MetadataTagsTest(unittest.TestCase):
    """タグ優先順位マージ・正規化・500文字トリム・必須項目検証を検証する。"""

    def _settings_with_contact(self) -> dict:
        settings = st.load_settings(Path("/nonexistent/settings.yaml"))
        settings["contact"]["url"] = "https://docs.google.com/forms/d/e/EXAMPLE_FORM/viewform"
        return settings

    def test_merge_order_normalization_and_hashtag_completion(self) -> None:
        """優先順位（clip_tag > 個別 > 固有 > 共通）で重複排除・正規化され、概要欄へ不足ハッシュタグが補完されること。"""
        settings = self._settings_with_contact()
        meta = {
            "title": "テスト切り抜き #Shorts",
            "description": (
                "面白いシーンです\n\n"
                "▼元チャンネル：サンプルVTuber\n"
                "https://www.youtube.com/channel/UC_SAMPLE_00000000000000\n\n"
                "▼元配信\n"
                "https://www.youtube.com/watch?v=VIDEO000001\n"
            ),
            "tags": ["#話題トピック", "サンプルVTuber", "shorts"],
        }

        res = mu.prepare_and_validate_metadata(meta, settings=settings, channel=SAMPLE_CHANNEL)

        # エラーなしで処理され、tags 配列からは # が除去・重複排除されていること
        self.assertEqual(res.errors, [])
        self.assertEqual(
            res.meta["tags"],
            [
                "サンプル切り抜き",  # 1. 配信者指定 clip_tag（最優先）
                "話題トピック",  # 2. 動画個別タグ（# 除去済み）
                "サンプルVTuber",  # 2. 動画個別タグ（大文字小文字含め後続重複は排除）
                "shorts",  # 2. 動画個別タグ（共通の Shorts と重複しない）
                "SampleVTuber",  # 3. チャンネル固有 default_tags
                "VTuber切り抜き",  # 4. 全体共通 base_tags
                "新人VTuber",
                "個人勢VTuber",
            ],
        )
        # 概要欄に不足していた必須 clip_tag と共通ハッシュタグが自動補完されていること
        self.assertIn("#サンプル切り抜き", res.meta["description"])
        self.assertIn("#新人VTuber", res.meta["description"])
        self.assertIn("#Shorts", res.meta["description"])
        self.assertIn("#サンプル切り抜き", res.added_hashtags)

    def test_trims_lowest_priority_tags_when_exceeding_500_chars(self) -> None:
        """タグ総文字数が 500 文字を超える場合、最優先の clip_tag を残し低優先タグから自動トリムされること。"""
        settings = self._settings_with_contact()
        # 500 文字を確実に超える大量の個別タグを用意
        long_tags = [f"トピックタグ_{i:02d}_" + ("あ" * 25) for i in range(20)]
        meta = {
            "title": "長大タグテスト",
            "description": "▼元配信\nhttps://www.youtube.com/watch?v=VIDEO000002\n#サンプル切り抜き",
            "tags": long_tags,
        }

        res = mu.prepare_and_validate_metadata(meta, settings=settings, channel=SAMPLE_CHANNEL)

        # 上限 500 文字以内に収まり、最優先の clip_tag が先頭に保持されていること
        self.assertEqual(res.errors, [])
        self.assertLessEqual(res.tags_total_chars, 500)
        self.assertEqual(res.meta["tags"][0], "サンプル切り抜き")
        self.assertTrue(len(res.trimmed_tags) > 0)
        self.assertTrue(any("自動トリム" in w for w in res.warnings))

    def test_missing_required_title_or_source_url_produces_errors(self) -> None:
        """タイトル空や元配信URL欠落など必須項目が解決できない場合にエラーを返すこと。"""
        settings = self._settings_with_contact()
        meta = {
            "title": "   ",
            "description": "元配信URLを書き忘れた概要欄",
            "tags": [],
        }

        res = mu.prepare_and_validate_metadata(meta, settings=settings, channel=SAMPLE_CHANNEL)

        self.assertTrue(any("タイトル" in e for e in res.errors))
        self.assertTrue(any("元配信 URL" in e for e in res.errors))

    def test_find_channel_from_description_channel_id(self) -> None:
        """明示指定がなくても概要欄に含まれるチャンネル URL/ID から対象チャンネルを自動特定できること。"""
        meta = {
            "title": "テスト",
            "description": "https://www.youtube.com/channel/UC_SAMPLE_00000000000000\nhttps://www.youtube.com/watch?v=VIDEO000003",
        }
        found = mu.find_channel_for_metadata(meta, [SAMPLE_CHANNEL])
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], SAMPLE_CHANNEL["id"])

    def test_manage_channels_approve_and_set_tags(self) -> None:
        """manage_channels.py の approve で初期タグが生成され、set-tags で固有・分類タグを更新できること。"""
        with tempfile.TemporaryDirectory() as tmp:
            ch_path = Path(tmp) / "channels.yaml"
            cand_path = Path(tmp) / "candidates.yaml"
            mc.save_yaml(
                cand_path,
                {
                    "version": 1,
                    "candidates": [
                        {
                            "id": "UC_TEST_00000000000001",
                            "name": "テストV",
                            "handle": "@test_v",
                            "channel_url": "https://www.youtube.com/channel/UC_TEST_00000000000001",
                            "clip_tag": "#テスト切り抜き",
                            "status": "pending_review",
                        }
                    ],
                },
            )
            with patch.object(mc, "CHANNELS_PATH", ch_path), patch.object(mc, "CANDIDATES_PATH", cand_path):
                mc.cmd_approve("@test_v")
                saved = mc.load_yaml(ch_path, "channels")["channels"]
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["default_tags"], ["テスト切り抜き", "テストV"])
                self.assertEqual(saved[0]["category_tags"], [])

                mc.cmd_set_tags("@test_v", ["#テストV", "TestV"], ["雑談,ホラー"])
                updated = mc.load_yaml(ch_path, "channels")["channels"][0]
                self.assertEqual(updated["default_tags"], ["テストV", "TestV"])
                self.assertEqual(updated["category_tags"], ["雑談", "ホラー"])


if __name__ == "__main__":
    unittest.main()
