"""セキュリティ・プライバシー強化（Issue #43）のユニットテスト。"""

from __future__ import annotations

from pathlib import Path
import socket
import sys
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.discovery import capture_evidence as ce  # noqa: E402
from scripts.discovery import check_clip_saturation as ccs  # noqa: E402
from scripts.publish import notify_alert as na  # noqa: E402


@pytest.mark.parametrize(
    ("raw_name", "expected"),
    [
        ("サンプル。 -Sample-", "サンプル。"),
        ("Sample Ch. 太郎 / Sample Taro", "太郎"),
        ("Alpha ch. 花子【新人VTuber】", "花子"),
        ("テストVTuber | Test VTuber", "テストVTuber"),
        ("-EnglishOnly-", "-EnglishOnly-"),
        ("Sample Ch.", "Sample Ch."),
    ],
)
def test_clean_name_generic_normalization(raw_name: str, expected: str) -> None:
    """check_clip_saturation.clean_name が特定固有名に依存せず汎用ルールで装飾・副題を除去できること。"""
    assert ccs.clean_name(raw_name) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/guide.txt",
        "http://localhost/admin",
        "https://sub.localhost/test",
        "http://127.0.0.1/internal",
        "http://10.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
    ],
)
def test_validate_public_http_url_rejects_ssrf_and_non_http(bad_url: str) -> None:
    """validate_public_http_url が非 HTTP(S) スキーム・localhost・プライベート/ループバック IP を拒否すること。"""
    with pytest.raises(ValueError):
        ce.validate_public_http_url(bad_url)


def test_validate_public_http_url_rejects_dns_resolving_to_private_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    """外部ドメインに見えても DNS 解決先がプライベート IP の場合は SSRF 対策として拒否すること。"""
    fake_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 443))]
    monkeypatch.setattr(ce.socket, "getaddrinfo", lambda *_a, **_kw: fake_info)

    with pytest.raises(ValueError, match="non-public IP"):
        ce.validate_public_http_url("https://internal.example.com/guideline")


def test_fetch_url_text_blocks_oversized_response_and_unsafe_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    """fetch_url_text がサイズ上限超過レスポンスおよびプライベート IP 宛リダイレクトを拒否すること。"""
    public_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    monkeypatch.setattr(ce.socket, "getaddrinfo", lambda *_a, **_kw: public_info)

    # 1) 上限超過レスポンスを拒否すること
    fake_resp = MagicMock()
    fake_resp.read.return_value = b"a" * 1025
    fake_resp.headers = {"Content-Type": "text/plain"}
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_resp
    fake_cm.__exit__.return_value = False

    fake_opener = MagicMock()
    fake_opener.open.return_value = fake_cm
    monkeypatch.setattr(ce.urllib.request, "build_opener", lambda *_a, **_kw: fake_opener)

    txt, err = ce.fetch_url_text("https://example.com/large", max_bytes=1024)
    assert txt is None
    assert err is not None and "exceeded max size" in err

    # 2) _SafeRedirectHandler がループバック宛リダイレクトを拒否すること
    handler = ce._SafeRedirectHandler(max_redirects=5)
    req = ce.urllib.request.Request("https://example.com/start")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/secret")


@pytest.mark.parametrize(
    ("url", "expected_provider"),
    [
        ("https://discord.com/api/webhooks/123/abc", "discord"),
        ("https://canary.discord.com/api/webhooks/123/abc", "discord"),
        ("https://discordapp.com/api/webhooks/123/abc", "discord"),
        ("https://hooks.slack.com/services/T0/B0/XX", "slack"),
        ("https://ntfy.sh/sample-topic", "ntfy"),
        ("https://ntfy.example.org/sample-topic", "ntfy"),
        # 偽装・部分一致ドメインは generic として扱われること
        ("https://evil-discord.com.attacker.example/hook", "generic"),
        ("https://discord.com.attacker.example/hook", "generic"),
        ("https://hooks.slack.com.attacker.example/hook", "generic"),
        ("https://fake-hooks.slack.com/hook", "generic"),
        ("https://evil-ntfy.sh.attacker.example/topic", "generic"),
    ],
)
def test_detect_webhook_provider_strict_hostname_matching(url: str, expected_provider: str) -> None:
    """detect_webhook_provider が正規ドメインのみ判定し、部分一致の偽装ホストを誤認しないこと。"""
    assert na.detect_webhook_provider(url) == expected_provider
