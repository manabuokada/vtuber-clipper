"""YouTube 動画メタデータ（タグ・ハッシュタグ・必須クレジット）の正規化と検証ユーティリティ。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
from typing import Any
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.settings import resolve_contact_config, resolve_metadata_config  # noqa: E402

HASHTAG_RE = re.compile(r"[#＃][^\s　#＃/／,、]+")
SOURCE_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?[^\s]*v=|live/|shorts/)|youtu\.be/)[A-Za-z0-9_-]{6,}",
    re.IGNORECASE,
)
CHANNEL_ID_RE = re.compile(r"\bUC[A-Za-z0-9_-]{20,}\b")
# 概要欄内で書式置換の対象外（保護）とするトークン（URL / ハッシュタグ / ハンドル）
PROTECTED_DESC_TOKEN_RE = re.compile(
    r"https?://[^\s　<>()「」『』【】]+"
    r"|[#＃][^\s　#＃/／,、]+"
    r"|(?<![A-Za-z0-9._%+-])@[A-Za-z0-9._-]+",
    re.IGNORECASE,
)
# 平文 HTTP URL の検知（概要欄では https:// のみを許可し、http:// はエラー停止する）
INSECURE_HTTP_URL_RE = re.compile(r"http://[^\s　<>()「」『』【】]+", re.IGNORECASE)
# YouTube 概要欄で書式変換（取り消し線・太字・斜体）が発動する ASCII 記号と安全な置換文字
YOUTUBE_FORMAT_ESCAPE_MAP = {
    "-": "\u2010",  # HYPHEN (‐)
    "*": "\uff0a",  # FULLWIDTH ASTERISK (＊)
    "_": "\uff3f",  # FULLWIDTH LOW LINE (＿)
}
# 同一行内で単語文字（_ を除く英数字・日本語文字）以外に囲まれた -word- / *word* / _word_ を検知する
YOUTUBE_FORMAT_PATTERN_RE = re.compile(
    r"(?<![^\W_])(?P<mark>[-*_])(?P<body>[^\s　\n]|[^\s　\n][^\n]*?[^\s　\n])(?P=mark)(?![^\W_])"
)


@dataclass
class MetadataResult:
    """メタデータの正規化・補完・検証結果。"""

    meta: dict[str, Any]
    tags_total_chars: int
    hashtag_count: int
    matched_channel: dict[str, Any] | None = None
    contact_url: str = ""
    contact_notice_added: bool = False
    added_tags: list[str] = field(default_factory=list)
    trimmed_tags: list[str] = field(default_factory=list)
    added_hashtags: list[str] = field(default_factory=list)
    escaped_formatting: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def normalize_tag(raw: str) -> str:
    """YouTube tags 配列向けに、先頭の # / ＃ や前後空白を取り除いたタグ文字列を返す。"""
    s = str(raw or "").strip()
    while s.startswith(("#", "＃")):
        s = s[1:].strip()
    return s


def normalize_hashtag(raw: str) -> str:
    """概要欄向けに、先頭に半角 # を付与し内部空白を除去したハッシュタグを返す。"""
    body = normalize_tag(raw)
    body = re.sub(r"[\s　]+", "", body)
    return f"#{body}" if body else ""


def extract_hashtags(text: str) -> list[str]:
    """テキスト中のハッシュタグを出現順に重複排除して抽出する。"""
    seen: set[str] = set()
    result: list[str] = []
    for m in HASHTAG_RE.findall(text or ""):
        norm = normalize_hashtag(m)
        key = norm.lower()
        if norm and key not in seen:
            seen.add(key)
            result.append(norm)
    return result


def _escape_single_match(text: str) -> str:
    """単一マッチ片に対し、入れ子・連続記号（例: *_Sample_*, --Sample--）を含めて収束するまで記号置換する。"""
    current = text
    for _ in range(10):

        def _repl_inner(m: re.Match[str]) -> str:
            mark = m.group("mark")
            body = m.group("body")
            if body.strip(mark + " \t　") == "":
                return m.group(0)
            esc = YOUTUBE_FORMAT_ESCAPE_MAP[mark]
            return f"{esc}{body}{esc}"

        updated = YOUTUBE_FORMAT_PATTERN_RE.sub(_repl_inner, current)
        if updated == current:
            break
        current = updated
    return current


def escape_youtube_description_formatting(description: str) -> tuple[str, list[tuple[str, str]]]:
    """YouTube 概要欄の書式誤発動（-取り消し線- / *太字* / _斜体_）を Unicode 類似記号へ置換して防止する。

    URL・ハッシュタグ・ハンドルは保護対象として変換せずそのまま維持する。
    """
    text = str(description or "")
    if not text:
        return text, []

    replacements: list[tuple[str, str]] = []
    out_parts: list[str] = []
    last_idx = 0

    def _process_plain_chunk(chunk: str) -> str:
        def _repl(m: re.Match[str]) -> str:
            mark = m.group("mark")
            body = m.group("body")
            if body.strip(mark + " \t　") == "":
                return m.group(0)
            orig = m.group(0)
            escaped = _escape_single_match(orig)
            if escaped != orig:
                replacements.append((orig, escaped))
            return escaped

        return YOUTUBE_FORMAT_PATTERN_RE.sub(_repl, chunk)

    for token_match in PROTECTED_DESC_TOKEN_RE.finditer(text):
        start, end = token_match.span()
        if start > last_idx:
            out_parts.append(_process_plain_chunk(text[last_idx:start]))
        out_parts.append(token_match.group(0))
        last_idx = end

    if last_idx < len(text):
        out_parts.append(_process_plain_chunk(text[last_idx:]))

    return "".join(out_parts), replacements


def find_insecure_http_urls(text: str) -> list[str]:
    """テキスト内に含まれる平文の http:// URL を出現順に重複排除して返す。"""
    seen: set[str] = set()
    urls: list[str] = []
    for raw in INSECURE_HTTP_URL_RE.findall(text or ""):
        key = raw.lower()
        if key not in seen:
            seen.add(key)
            urls.append(raw)
    return urls


def calc_youtube_tags_chars(tags: list[str]) -> int:
    """YouTube Data API の 500 文字制限相当のタグ総文字数を算出する。

    スペースを含むタグは API 内部で引用符 2 文字分が加算され、タグ間のカンマ区切りも 1 文字として数えられる。
    """
    if not tags:
        return 0
    total = 0
    for idx, t in enumerate(tags):
        if idx > 0:
            total += 1  # カンマ区切り
        total += len(t) + (2 if (" " in t or "　" in t) else 0)
    return total


def load_channels(channels_path: Path) -> list[dict[str, Any]]:
    """config/channels.yaml からチャンネル一覧を読み込む（未存在時は空リスト）。"""
    if not channels_path.exists():
        return []
    data = yaml.safe_load(channels_path.read_text(encoding="utf-8")) or {}
    return list(data.get("channels") or [])


def find_channel_for_metadata(
    meta: dict[str, Any],
    channels: list[dict[str, Any]],
    channel_hint: str | None = None,
) -> dict[str, Any] | None:
    """CLI ヒント、メタデータ内のチャンネル指定、または概要欄のチャンネル URL/ID から対象チャンネルを特定する。"""
    if not channels:
        return None

    hints = [
        channel_hint,
        meta.get("channel_id"),
        meta.get("channel_handle"),
        meta.get("channel_name"),
    ]
    for h in hints:
        if not h:
            continue
        q = str(h).strip().lower()
        q_no_at = q.lstrip("@")
        for ch in channels:
            cid = str(ch.get("id") or "").lower()
            handle = str(ch.get("handle") or "").lower()
            name = str(ch.get("name") or "").lower()
            if q in {cid, handle, name} or (handle and handle.lstrip("@") == q_no_at):
                return ch

    desc = str(meta.get("description") or "")
    for cid in CHANNEL_ID_RE.findall(desc):
        for ch in channels:
            if str(ch.get("id") or "") == cid:
                return ch

    for ch in channels:
        ch_url = str(ch.get("channel_url") or "").strip()
        if ch_url and ch_url in desc:
            return ch
        handle = str(ch.get("handle") or "").strip()
        if handle and handle in desc:
            return ch

    return None


def prepare_and_validate_metadata(
    meta: dict[str, Any],
    *,
    settings: dict[str, Any],
    channel: dict[str, Any] | None = None,
) -> MetadataResult:
    """メタデータのタグ・ハッシュタグを優先順位に従ってマージ・正規化し、必須項目を検証する。

    タグ優先順位:
      1. 配信者指定 clip_tag（最優先）
      2. 動画個別トピックタグ（meta["tags"]）
      3. チャンネル固有 default_tags（channels.yaml）
      4. 全体共通 base_tags（settings.yaml）
    """
    updated = deepcopy(meta)
    mcfg = resolve_metadata_config(settings)
    max_tags_chars = mcfg["max_tags_total_chars"]
    max_desc_hashtags = mcfg["max_description_hashtags"]

    warnings: list[str] = []
    errors: list[str] = []

    raw_existing_tags = [normalize_tag(t) for t in (updated.get("tags") or [])]
    existing_tag_keys = {t.lower() for t in raw_existing_tags if t}

    clip_tag_raw = (channel or {}).get("clip_tag")
    clip_tag_norm = normalize_tag(clip_tag_raw) if clip_tag_raw else ""
    clip_hashtag = normalize_hashtag(clip_tag_raw) if clip_tag_raw else ""

    channel_default_tags = [normalize_tag(t) for t in ((channel or {}).get("default_tags") or [])]
    base_tags = [normalize_tag(t) for t in mcfg["base_tags"]]

    # 優先順位どおりに重複排除してマージ
    ordered_candidates: list[str] = []
    if clip_tag_norm:
        ordered_candidates.append(clip_tag_norm)
    ordered_candidates.extend(raw_existing_tags)
    ordered_candidates.extend(channel_default_tags)
    ordered_candidates.extend(base_tags)

    merged_tags: list[str] = []
    seen_keys: set[str] = set()
    for tag in ordered_candidates:
        if not tag:
            continue
        key = tag.lower()
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged_tags.append(tag)

    # 500 文字上限に収まるよう優先度の低い末尾タグから自動トリム
    kept_tags: list[str] = []
    trimmed_tags: list[str] = []
    for tag in merged_tags:
        trial = kept_tags + [tag]
        if calc_youtube_tags_chars(trial) <= max_tags_chars:
            kept_tags = trial
        else:
            trimmed_tags.append(tag)

    if trimmed_tags:
        warnings.append(
            f"タグ総文字数が上限 ({max_tags_chars} 文字) を超過したため低優先タグ {len(trimmed_tags)} 件を自動トリムしました: "
            + ", ".join(trimmed_tags)
        )

    added_tags = [t for t in kept_tags if t.lower() not in existing_tag_keys]
    updated["tags"] = kept_tags
    tags_total_chars = calc_youtube_tags_chars(kept_tags)

    # 概要欄ハッシュタグの正規化・補完
    desc = str(updated.get("description") or "")
    existing_hashtags = extract_hashtags(desc)
    existing_ht_keys = {h.lower() for h in existing_hashtags}

    added_hashtags: list[str] = []
    if clip_hashtag and clip_hashtag.lower() not in existing_ht_keys:
        added_hashtags.append(clip_hashtag)
        existing_ht_keys.add(clip_hashtag.lower())

    for raw_bh in mcfg["base_hashtags"]:
        bh = normalize_hashtag(raw_bh)
        if not bh or bh.lower() in existing_ht_keys:
            continue
        if len(existing_hashtags) + len(added_hashtags) >= max_desc_hashtags:
            break
        added_hashtags.append(bh)
        existing_ht_keys.add(bh.lower())

    if added_hashtags:
        suffix = " ".join(added_hashtags)
        desc = f"{desc.rstrip()}\n\n{suffix}" if desc.strip() else suffix
        updated["description"] = desc

    # 外部向け通報先（contact.url）の必須検証および概要欄への自動追記
    ccfg = resolve_contact_config(settings)
    contact_url = ccfg["url"]
    contact_notice_added = False
    if not contact_url:
        if ccfg["require_on_upload"]:
            errors.append(
                "必須通報先エラー: 外部向け通報先（contact.url）が未設定です。"
                "config/settings.yaml の contact.url に専用 Google フォーム URL を設定してください。"
            )
        else:
            warnings.append("外部向け通報先（contact.url）が未設定です。")
    elif contact_url not in desc:
        template = ccfg["notice_template"]
        notice = (
            template.format(contact_url=contact_url)
            if "{contact_url}" in template
            else f"{template}\n{contact_url}"
        ).strip()
        desc = f"{desc.rstrip()}\n\n{notice}" if desc.strip() else notice
        updated["description"] = desc
        contact_notice_added = True

    # YouTube 概要欄の書式誤発動（-取り消し線- / *太字* / _斜体_）を自動エスケープ
    desc, escaped_formatting = escape_youtube_description_formatting(desc)
    updated["description"] = desc

    final_hashtags = extract_hashtags(desc)
    if len(final_hashtags) > max_desc_hashtags:
        warnings.append(
            f"概要欄ハッシュタグ数が推奨上限 ({max_desc_hashtags} 件) を超過しています: 現在 {len(final_hashtags)} 件"
        )

    # 必須項目・安全性チェック（解決できない場合はエラー停止）
    title = str(updated.get("title") or "").strip()
    if not title:
        errors.append("必須項目エラー: タイトル（title）が空です。")

    insecure_http_urls = find_insecure_http_urls(desc)
    if insecure_http_urls:
        errors.append(
            "非 HTTPS URL エラー: 概要欄に平文の http:// URL が含まれています（https:// を使用してください）: "
            + ", ".join(insecure_http_urls)
        )

    if not SOURCE_URL_RE.search(desc):
        errors.append(
            "必須クレジットエラー: 概要欄（description）に元配信 URL（YouTube 動画 URL）が含まれていません。"
        )

    if clip_tag_norm:
        in_tags = any(t.lower() == clip_tag_norm.lower() for t in kept_tags)
        in_desc = any(h.lower() == clip_hashtag.lower() for h in final_hashtags)
        if not in_tags or not in_desc:
            errors.append(
                f"必須切り抜きタグエラー: 対象チャンネル指定の必須タグ '{clip_hashtag}' を "
                "tags または概要欄へ反映できませんでした。"
            )

    return MetadataResult(
        meta=updated,
        tags_total_chars=tags_total_chars,
        hashtag_count=len(final_hashtags),
        matched_channel=channel,
        contact_url=contact_url,
        contact_notice_added=contact_notice_added,
        added_tags=added_tags,
        trimmed_tags=trimmed_tags,
        added_hashtags=added_hashtags,
        escaped_formatting=escaped_formatting,
        warnings=warnings,
        errors=errors,
    )


def format_metadata_report(result: MetadataResult, *, max_tags_chars: int = 500) -> str:
    """--dry-run およびアップロード実行時のメタデータ検証レポートを整形する。"""
    ch_label = (
        f"{result.matched_channel.get('name')} ({result.matched_channel.get('handle')})"
        if result.matched_channel
        else "(未特定 / 汎用チェック)"
    )
    clip_tag_label = (result.matched_channel or {}).get("clip_tag") or "(なし)"
    if result.contact_url:
        contact_status = "設定済み（概要欄へ自動追記）" if result.contact_notice_added else "設定済み（記載あり）"
    else:
        contact_status = "未設定"
    lines = [
        "=== メタデータ・タグ検証結果 ===",
        f"対象チャンネル : {ch_label}",
        f"必須 clip_tag  : {clip_tag_label}",
        f"通報窓口 URL   : {contact_status}",
        f"確定タグ数     : {len(result.meta.get('tags') or [])} 件 ({result.tags_total_chars}/{max_tags_chars} 文字)",
        f"概要欄タグ数   : {result.hashtag_count} 件",
    ]
    if result.added_tags:
        lines.append(f"自動補完タグ   : {', '.join(result.added_tags)}")
    if result.added_hashtags:
        lines.append(f"自動補完#タグ  : {' '.join(result.added_hashtags)}")
    if result.escaped_formatting:
        formatted_pairs = ", ".join(f"{before} -> {after}" for before, after in result.escaped_formatting)
        lines.append(f"書式誤発動防止 : {formatted_pairs}")
    for w in result.warnings:
        lines.append(f"[WARN] {w}")
    for e in result.errors:
        lines.append(f"[ERROR] {e}")
    return "\n".join(lines)
