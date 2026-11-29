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

    def test_escape_youtube_description_formatting_and_idempotency(self) -> None:
        """YouTube 概要欄の -取り消し線- / *太字* / _斜体_ 誤発動が Unicode 類似記号へ置換され、再適用しても冪等であること。"""
        src = (
            "▼元チャンネル：サンプル。 -Sample-\n"
            "サブ表記：（-Foo-Bar-）\n"
            "*重要なお知らせ* と _斜体テスト_ と *_複合装飾_*\n"
        )
        escaped, replacements = mu.escape_youtube_description_formatting(src)

        # 各種書式記号が YouTube パーサ非対象の Unicode 類似記号へ置換されていること
        self.assertIn("▼元チャンネル：サンプル。 \u2010Sample\u2010", escaped)
        self.assertIn("サブ表記：（\u2010Foo-Bar\u2010）", escaped)
        self.assertIn("\uff0a重要なお知らせ\uff0a", escaped)
        self.assertIn("\uff3f斜体テスト\uff3f", escaped)
        self.assertIn("\uff0a\uff3f複合装飾\uff3f\uff0a", escaped)
        self.assertEqual(
            replacements,
            [
                ("-Sample-", "\u2010Sample\u2010"),
                ("-Foo-Bar-", "\u2010Foo-Bar\u2010"),
                ("*重要なお知らせ*", "\uff0a重要なお知らせ\uff0a"),
                ("_斜体テスト_", "\uff3f斜体テスト\uff3f"),
                ("*_複合装飾_*", "\uff0a\uff3f複合装飾\uff3f\uff0a"),
            ],
        )

        # 2 回目を適用しても変化しない（冪等である）こと
        escaped_again, replacements_again = mu.escape_youtube_description_formatting(escaped)
        self.assertEqual(escaped_again, escaped)
        self.assertEqual(replacements_again, [])

    def test_escape_preserves_urls_handles_hashtags_dates_and_bullets(self) -> None:
        """URL・ハンドル・ハッシュタグ・日付・単語内ハイフン・箇条書き・区切り線が誤変換されないこと。"""
        src = (
            "配信日: 2026-11-29 / 型番 foo-bar-baz / 切り抜き-前編 と 切り抜き-後編\n"
            "---\n"
            "***\n"
            "- 箇条書き項目1\n"
            "- 箇条書き項目2\n"
            "担当: @sample_user_1 / @sample__two / @sample-name-ch\n"
            "▼元配信\n"
            "https://www.youtube.com/watch?v=abc-def_ghi-123\n"
            "https://docs.google.com/forms/d/e/1FAIpQL_SAMPLE-ID_01/viewform\n"
            "#sample_tag_1 #sample-tag-2\n"
        )
        escaped, replacements = mu.escape_youtube_description_formatting(src)

        self.assertEqual(escaped, src)
        self.assertEqual(replacements, [])

    def test_prepare_metadata_escapes_formatting_and_reports_in_dry_run(self) -> None:
        """prepare_and_validate_metadata で自動エスケープが行われ、--dry-run レポートに変換前後が表示されること。"""
        settings = self._settings_with_contact()
        meta = {
            "title": "テスト切り抜き #Shorts",
            "description": (
                "▼元チャンネル：サンプル。 -Sample-\n"
                "https://www.youtube.com/channel/UC_SAMPLE_00000000000000\n\n"
                "▼元配信\n"
                "https://www.youtube.com/watch?v=VIDEO000004\n"
            ),
            "tags": ["テスト"],
        }

        res = mu.prepare_and_validate_metadata(meta, settings=settings, channel=SAMPLE_CHANNEL)
        report = mu.format_metadata_report(res)

        self.assertEqual(res.errors, [])
        self.assertIn("▼元チャンネル：サンプル。 \u2010Sample\u2010", res.meta["description"])
        self.assertNotIn("-Sample-", res.meta["description"])
        self.assertEqual(res.escaped_formatting, [("-Sample-", "\u2010Sample\u2010")])
        self.assertIn("書式誤発動防止 : -Sample- -> \u2010Sample\u2010", report)

    def test_insecure_http_url_produces_validation_error(self) -> None:
        """概要欄または通報先に平文の http:// URL が含まれる場合、URL を壊さず検証エラーで停止すること。"""
        settings = self._settings_with_contact()
        meta = {
            "title": "非HTTPS URL テスト",
            "description": (
                "▼元配信\n"
                "http://www.youtube.com/watch?v=VIDEO-000005\n"
                "参考: http://example.com/foo-bar-\n"
            ),
            "tags": [],
        }

        res = mu.prepare_and_validate_metadata(meta, settings=settings, channel=SAMPLE_CHANNEL)

        # URL 文字列自体は保護されて壊れないこと
        self.assertIn("http://www.youtube.com/watch?v=VIDEO-000005", res.meta["description"])
        self.assertIn("http://example.com/foo-bar-", res.meta["description"])
        # 平文 HTTP URL の検証エラーが返ること
        self.assertTrue(any("非 HTTPS URL エラー" in e for e in res.errors))
        self.assertTrue(any("http://www.youtube.com/watch?v=VIDEO-000005" in e for e in res.errors))
        self.assertTrue(any("http://example.com/foo-bar-" in e for e in res.errors))


if __name__ == "__main__":
    unittest.main()
