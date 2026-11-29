"""候補探索の検出精度向上（/about・外部ガイドラインURL・新着順検索・年月動的生成：Issue #28）のユニットテスト。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import settings as st  # noqa: E402
from scripts.discovery import discover_candidates as dc  # noqa: E402


def test_build_keyword_specs_dynamic_year_month_across_january() -> None:
    """1 月実行時に当月(1月)・前月(前年12月)・当年が動的に生成され、固定年月に依存しないこと。"""
    jan_specs = dc.build_keyword_specs("newcomer", today=date(2027, 1, 10))
    keywords = [kw for kw, _ in jan_specs]
    assert any("2027年1月" in kw for kw in keywords)
    assert any("2026年12月" in kw for kw in keywords)

    micro_specs = dc.build_keyword_specs("micro_debut", today=date(2027, 1, 10))
    assert any("2027" in kw for kw, _ in micro_specs)
    assert not any("2026" in kw for kw, _ in micro_specs)


def test_build_search_specs_supports_relevance_date_and_both() -> None:
    """search_sort（relevance / date / both）に応じて ytsearch と sp=CAI%3D 新着順 URL が正しく生成されること。"""
    rel = dc.build_search_specs("default", search_sort="relevance", today=date(2026, 11, 29))
    assert len(rel) == 4
    assert all(s["sort"] == "relevance" and s["target"].startswith("ytsearch15:") for s in rel)

    dt = dc.build_search_specs("default", search_sort="date", today=date(2026, 11, 29))
    assert len(dt) == 4
    for s in dt:
        assert s["sort"] == "date"
        assert s["target"].startswith("https://www.youtube.com/results?search_query=")
        assert s["target"].endswith("&sp=CAI%3D")
        assert "%253D" not in s["target"]  # 二重エンコードされていないこと
        assert s["playlist_end"] == 15

    both = dc.build_search_specs("default", search_sort="both", today=date(2026, 11, 29))
    assert len(both) == 8
    assert [s["sort"] for s in both[:4]] == ["relevance", "date", "relevance", "date"]


def test_interleave_search_results_balances_multiple_queries() -> None:
    """関連度順・新着順などの検索結果がラウンドロビンで交互に結合されること。"""
    merged = dc.interleave_search_results(
        [
            [{"id": "r1"}, {"id": "r2"}, {"id": "r3"}],
            [{"id": "d1"}, {"id": "d2"}],
        ]
    )
    assert [m["id"] for m in merged] == ["r1", "d1", "r2", "d2", "r3"]


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://www.youtube.com/@sample_vtuber", "https://www.youtube.com/@sample_vtuber/about"),
        ("https://www.youtube.com/@sample_vtuber/videos", "https://www.youtube.com/@sample_vtuber/about"),
        ("https://www.youtube.com/channel/UC_SAMPLE_00000000000000/streams/", "https://www.youtube.com/channel/UC_SAMPLE_00000000000000/about"),
        ("https://www.youtube.com/channel/UC_SAMPLE_00000000000000/about", "https://www.youtube.com/channel/UC_SAMPLE_00000000000000/about"),
        ("", ""),
    ],
)
def test_build_channel_about_url_normalizes_channel_paths(raw_url: str, expected: str) -> None:
    """build_channel_about_url が各種チャンネル URL 形式から正規の /about URL を生成すること。"""
    assert dc.build_channel_about_url(raw_url) == expected


def test_evaluate_candidate_guidelines_adopts_from_channel_about_and_blocks_negative() -> None:
    """動画概要欄に言及がなくても /about の記載で候補採用され、いずれかに禁止記載があれば確実に除外されること。"""
    # 1) 動画概要欄に言及なし + /about に切り抜き大歓迎とタグあり -> 採用
    res = dc.evaluate_candidate_guidelines(
        video_description="今日は雑談配信です！\nhttps://x.com/sample_v",
        about_description="個人勢VTuberです。\n切り抜き大歓迎！タグは #サンプル切り抜き\nhttps://lit.link/samplev",
        require_strong_welcome=True,
    )
    assert res is not None
    assert res["explicit_clip_ok"] is True
    assert res["strong_welcome"] is True
    assert res["clip_tag"] == "#サンプル切り抜き"
    assert res["guideline_locations"] == ["channel_about"]
    assert res["external_guideline_urls"] == ["https://lit.link/samplev"]
    assert res["x_url"] == "https://x.com/sample_v"

    # 2) 動画概要欄は OK でも /about に切り抜き禁止があれば除外されること
    blocked = dc.evaluate_candidate_guidelines(
        video_description="切り抜き歓迎です #サンプル切り抜き",
        about_description="※現在、切り抜き禁止としております。",
        require_strong_welcome=False,
    )
    assert blocked is None

    # 3) 外部ガイドライン本文に言及がある場合も補助判定で拾えること
    ext_res = dc.evaluate_candidate_guidelines(
        video_description="リンク集: https://lit.link/samplev",
        about_description="",
        external_texts=[("https://lit.link/samplev", "二次創作・切り抜きOK！ハッシュタグ #外部タグ")],
        require_strong_welcome=False,
    )
    assert ext_res is not None
    assert ext_res["guideline_locations"] == ["external_guideline"]
    assert ext_res["clip_tag"] == "#外部タグ"


def test_extract_external_guideline_urls_filters_domains_and_trims_punctuation() -> None:
    """lit.link 等のプロフィール・ガイドライン URL を抽出し、SNS/YouTube/不正 URL や末尾記号を適切に処理すること。"""
    text = (
        "配信URL: https://www.youtube.com/watch?v=VID000001\n"
        "X: https://x.com/sample_user\n"
        "マシュマロ: https://marshmallow-qa.com/sample_user\n"
        "プロフィールまとめ: https://lit.link/sample_user。\n"
        "壊れたURL: https://example.org:invalidport/rules\n"
        "詳細ガイドラインはこちら（https://example.org/rules/clip）\n"
        "別リンク: https://profcard.info/u/sample123\n"
    )
    urls = dc.extract_external_guideline_urls(text)
    assert urls == [
        "https://lit.link/sample_user",
        "https://example.org/rules/clip",
        "https://profcard.info/u/sample123",
    ]


def test_resolve_discovery_config_new_precision_fields_and_fallback(tmp_path: Path) -> None:
    """settings.yaml の新規探索精度項目（search_sort / check_channel_about / fetch_external_guideline）が優先順位通り解決されること。"""
    base = st.load_settings(tmp_path / "missing_settings.yaml")
    assert base["discovery"]["search_sort"] == "both"
    assert base["discovery"]["check_channel_about"] is True
    assert base["discovery"]["fetch_external_guideline"] is False

    # 不正な search_sort はデフォルト（both）へフォールバックすること
    base["discovery"]["search_sort"] = "invalid_sort"
    resolved_fallback = st.resolve_discovery_config(base)
    assert resolved_fallback["search_sort"] == "both"

    # CLI 引数が settings.yaml を上書きすること
    resolved_cli = st.resolve_discovery_config(
        base,
        search_sort="date",
        check_channel_about=False,
        fetch_external_guideline=True,
    )
    assert resolved_cli["search_sort"] == "date"
    assert resolved_cli["check_channel_about"] is False
    assert resolved_cli["fetch_external_guideline"] is True
