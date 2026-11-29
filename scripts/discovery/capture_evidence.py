#!/usr/bin/env python3
"""
切り抜き許諾のエビデンス（動画概要欄全文・外部ガイドラインページ・取得日時・SHA-256ハッシュ）を
work/evidence/<channel_id>/<YYYY-MM-DD>/ に保全し、config/candidates.yaml へ紐付けるスクリプト。

使い方:
  ./.venv/bin/python scripts/discovery/capture_evidence.py @handle1 @handle2
  ./.venv/bin/python scripts/discovery/capture_evidence.py --all-strong
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import hashlib
from html.parser import HTMLParser
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import urljoin, urlparse
import urllib.request
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.common.runtime import resolve_ytdlp_executable  # noqa: E402

CANDIDATES_PATH = BASE_DIR / "config" / "candidates.yaml"
EVIDENCE_ROOT = BASE_DIR / "work" / "evidence"
JST = timezone(timedelta(hours=9))

URL_RE = re.compile(r"https?://[^\s\)\]>」』]+")
GUIDELINE_HINT_RE = re.compile(r"ガイドライン|規約|利用|二次創作|切り抜き|ルール|lit\.link|profcard|notion|note\.com", re.I)
CONDITION_RE = re.compile(r"切り抜き|二次創作|ガイドライン|規約|禁止|NG|ＮＧ|注意|悪意|歌枠|コラボ|収益|クレジット|URL|リンク|タグ", re.I)


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip = True
        elif tag in {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self._skip = False

    def handle_data(self, data):
        if not self._skip:
            t = data.strip()
            if t:
                self.parts.append(t)

    def get_text(self) -> str:
        raw = " ".join(self.parts)
        lines = [re.sub(r"\s+", " ", l).strip() for l in raw.splitlines()]
        return "\n".join(l for l in lines if l)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


MAX_EXTERNAL_FETCH_BYTES = 2 * 1024 * 1024  # 外部ガイドライン取得の上限（2 MB）
MAX_REDIRECTS = 5


def _is_disallowed_ip(ip_str: str) -> bool:
    """SSRF 対策として、非公開・ループバック・予約済み IP アドレスに該当するか判定する。"""
    addr = ipaddress.ip_address(ip_str)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_http_url(url: str) -> str:
    """外部ガイドライン取得向けに、安全な公開 HTTP(S) URL かどうかを検証する（SSRF 対策）。"""
    parsed = urlparse(str(url or "").strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"disallowed URL scheme: {scheme or '(empty)'}")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL hostname is empty")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError(f"disallowed local hostname: {host}")

    # IP リテラル指定の場合は直接検証
    try:
        if _is_disallowed_ip(host):
            raise ValueError(f"disallowed non-public IP: {host}")
        return url
    except ValueError as e:
        if "disallowed non-public IP" in str(e):
            raise

    # ホスト名を DNS 解決し、解決先の全 IP が公開アドレスであることを検証
    port = parsed.port or (443 if scheme == "https" else 80)
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"could not resolve hostname: {host}")
    for _family, _type, _proto, _canonname, sockaddr in infos:
        ip_str = sockaddr[0]
        if _is_disallowed_ip(ip_str):
            raise ValueError(f"disallowed non-public IP resolved for {host}: {ip_str}")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """リダイレクト回数上限および遷移先 URL の SSRF 検証を強制するハンドラ。"""

    def __init__(self, max_redirects: int = MAX_REDIRECTS):
        super().__init__()
        self._max_redirects = max_redirects
        self._redirect_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirect_count += 1
        if self._redirect_count > self._max_redirects:
            raise ValueError(f"too many redirects (>{self._max_redirects})")
        resolved = urljoin(req.full_url, newurl)
        validate_public_http_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def fetch_url_text(url: str, *, max_bytes: int = MAX_EXTERNAL_FETCH_BYTES) -> tuple[str | None, str | None]:
    try:
        validate_public_http_url(url)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"},
        )
        opener = urllib.request.build_opener(_SafeRedirectHandler())
        with opener.open(req, timeout=12) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None, f"fetch_error: response exceeded max size ({max_bytes} bytes)"
            ctype = resp.headers.get("Content-Type", "")
            text = raw.decode("utf-8", errors="replace")
            if "html" in ctype.lower() or "<html" in text[:500].lower():
                p = TextExtractor()
                p.feed(text)
                return p.get_text(), sha256_bytes(raw)
            return text, sha256_bytes(raw)
    except Exception as e:
        return None, f"fetch_error: {e}"


def find_guideline_urls(desc: str) -> list[str]:
    lines = desc.splitlines()
    found = []
    for i, line in enumerate(lines):
        urls = URL_RE.findall(line)
        if not urls:
            continue
        context = " ".join(lines[max(0, i - 2) : min(len(lines), i + 2)])
        for u in urls:
            if any(skip in u for skip in ("youtube.com/watch", "youtu.be", "x.com/", "twitter.com/", "marshmallow-qa.com", "instagram.com", "tiktok.com")):
                continue
            if GUIDELINE_HINT_RE.search(context) or GUIDELINE_HINT_RE.search(u):
                if u not in found:
                    found.append(u)
    return found


def capture_one(cand: dict) -> dict:
    now = datetime.now(JST)
    day_str = now.strftime("%Y-%m-%d")
    cid = cand["id"]
    ev_dir = EVIDENCE_ROOT / cid / day_str
    ev_dir.mkdir(parents=True, exist_ok=True)

    video_url = cand["sample_video"]["url"]
    p = subprocess.run(
        [resolve_ytdlp_executable(), "--dump-single-json", "--skip-download", "--no-warnings", "--no-playlist", video_url],
        capture_output=True,
        text=True,
        timeout=35,
    )
    if p.returncode != 0 or not p.stdout.strip():
        return {"error": f"yt-dlp failed for {video_url}", "channel": cand["name"]}

    meta = json.loads(p.stdout)
    desc = meta.get("description") or ""
    desc_bytes = desc.encode("utf-8")
    desc_path = ev_dir / "video_description.txt"
    desc_path.write_bytes(desc_bytes)

    matched_lines = [l.strip() for l in desc.splitlines() if CONDITION_RE.search(l)]
    ext_urls = find_guideline_urls(desc)
    external_docs = []
    for idx, u in enumerate(ext_urls[:3], 1):
        txt, h = fetch_url_text(u)
        if txt:
            out_file = ev_dir / f"guideline_external_{idx}.txt"
            out_file.write_text(f"Source URL: {u}\nCaptured At: {now.isoformat()}\n\n{txt}\n", encoding="utf-8")
            ext_matched = [l.strip() for l in txt.splitlines() if CONDITION_RE.search(l)][:15]
            external_docs.append({
                "url": u,
                "saved_file": out_file.relative_to(BASE_DIR).as_posix(),
                "sha256": h,
                "matched_lines": ext_matched,
            })
        else:
            external_docs.append({"url": u, "error": h})

    record = {
        "captured_at": now.isoformat(),
        "channel_id": cid,
        "channel_name": cand["name"],
        "handle": cand.get("handle"),
        "channel_url": cand.get("channel_url"),
        "source_video_url": video_url,
        "source_video_title": meta.get("title"),
        "source_video_upload_date": meta.get("upload_date"),
        "description_file": desc_path.relative_to(BASE_DIR).as_posix(),
        "description_sha256": sha256_bytes(desc_bytes),
        "matched_lines": matched_lines,
        "external_guidelines": external_docs,
    }
    ev_json_path = ev_dir / "evidence.json"
    ev_json_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    cand["evidence"] = {
        "captured_at": now.isoformat(),
        "evidence_json": ev_json_path.relative_to(BASE_DIR).as_posix(),
        "description_file": desc_path.relative_to(BASE_DIR).as_posix(),
        "description_sha256": record["description_sha256"],
        "external_guideline_urls": ext_urls,
    }
    return record


def main():
    parser = argparse.ArgumentParser(description="切り抜き許諾エビデンス保全ツール")
    parser.add_argument("targets", nargs="*", help="対象の handle / channel_id / name")
    parser.add_argument("--all-strong", action="store_true", help="strong_welcome または explicit_clip_ok な小規模候補を全取得")
    args = parser.parse_args()

    data = yaml.safe_load(CANDIDATES_PATH.read_text(encoding="utf-8"))
    cands = data.get("candidates", [])

    selected = []
    if args.all_strong:
        selected = [c for c in cands if c.get("explicit_clip_ok") and (c.get("subscribers") or 99999) <= 2000]
    else:
        qset = {t.lower().lstrip("@") for t in args.targets}
        for c in cands:
            keys = {
                str(c.get("id") or "").lower(),
                str(c.get("handle") or "").lower().lstrip("@"),
                str(c.get("name") or "").lower(),
            }
            if keys & qset:
                selected.append(c)

    if not selected:
        print("対象候補が見つかりませんでした。", file=sys.stderr)
        sys.exit(1)

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(capture_one, selected))

    CANDIDATES_PATH.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8",
    )

    for r in results:
        if "error" in r:
            print(f"[ERROR] {r['channel']}: {r['error']}")
            continue
        print(f"\n=== {r['channel_name']} ({r['handle']}) ===")
        print(f"Evidence JSON : {r['description_file'].replace('video_description.txt', 'evidence.json')}")
        print(f"Desc SHA-256  : {r['description_sha256'][:16]}...")
        print("概要欄の規約・条件抜粋:")
        for line in r["matched_lines"][:12]:
            print(f"  - {line}")
        if r["external_guidelines"]:
            print("外部ガイドライン取得結果:")
            for ext in r["external_guidelines"]:
                if "saved_file" in ext:
                    print(f"  [OK] {ext['url']} -> {ext['saved_file']}")
                    for el in ext["matched_lines"][:8]:
                        print(f"       * {el[:100]}")
                else:
                    print(f"  [WARN] {ext['url']} ({ext.get('error')})")


if __name__ == "__main__":
    main()
