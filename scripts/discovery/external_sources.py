"""外部の新人 VTuber ディレクトリから YouTube チャンネル ID 一覧を取得するモジュール。

各ソースは robots.txt および利用規約を尊重し、公開ページのみを軽量取得する。
将来的に新しいディレクトリを追加する場合は SOURCE_FETCHERS に登録するだけで拡張できる。
"""

from __future__ import annotations

from collections.abc import Callable
import re
import requests

USER_AGENT = "Mozilla/5.0 (compatible; vtuber-clipper/1.0; +https://github.com/manabuokada/vtuber-clipper)"
VTUBERDISCOVERY_URL = "https://vtuberdiscovery.com/"

YOUTUBE_CHANNEL_ID_URL_RE = re.compile(
    r"https?://(?:www\.)?youtube\.com/channel/(UC[A-Za-z0-9_-]{20,})",
    re.IGNORECASE,
)


def extract_youtube_channel_ids(html_text: str) -> list[str]:
    """HTML テキストから YouTube チャンネル ID（UC...）を重複排除・順序維持で抽出する。"""
    seen: set[str] = set()
    ids: list[str] = []
    for m in YOUTUBE_CHANNEL_ID_URL_RE.finditer(str(html_text or "")):
        cid = m.group(1)
        if cid not in seen:
            seen.add(cid)
            ids.append(cid)
    return ids


def fetch_vtuberdiscovery_channel_ids(*, timeout: int = 15) -> list[str]:
    """VTuber Discovery Hub (vtuberdiscovery.com) の公開ページからチャンネル ID 一覧を取得する。"""
    resp = requests.get(
        VTUBERDISCOVERY_URL,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    resp.raise_for_status()
    return extract_youtube_channel_ids(resp.text)


SOURCE_FETCHERS: dict[str, Callable[..., list[str]]] = {
    "vtuberdiscovery": fetch_vtuberdiscovery_channel_ids,
}


def fetch_external_source_channel_ids(
    sources: list[str],
    *,
    timeout: int = 15,
) -> tuple[list[str], list[tuple[str, str]]]:
    """指定された外部ソース群からチャンネル ID を集約取得し、(ID一覧, 失敗リスト) を返す。"""
    seen: set[str] = set()
    collected: list[str] = []
    failures: list[tuple[str, str]] = []

    for src in sources:
        name = str(src).strip().lower()
        fetcher = SOURCE_FETCHERS.get(name)
        if fetcher is None:
            failures.append((name, f"未対応の外部ソース: {name}"))
            continue
        try:
            ids = fetcher(timeout=timeout)
        except Exception as exc:
            failures.append((name, f"{type(exc).__name__}: {str(exc)[:160]}"))
            continue
        for cid in ids:
            if cid not in seen:
                seen.add(cid)
                collected.append(cid)

    return collected, failures
