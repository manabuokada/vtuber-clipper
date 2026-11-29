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
        "http://100.64.0.1/cgnat",  # RFC 6598 共有アドレス空間（is_global=False）
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
    ],
)
def test_validate_public_http_url_rejects_ssrf_and_non_http(bad_url: str) -> None:
    """validate_public_http_url が非 HTTP(S) スキーム・localhost・CGNAT含む非グローバル IP を拒否すること。"""
    with pytest.raises(ValueError):
        ce.validate_public_http_url(bad_url)


def test_validate_public_http_url_rejects_dns_resolving_to_non_global_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    """外部ドメインに見えても DNS 解決先がプライベート／CGNAT IP の場合は SSRF 対策として拒否すること。"""
    for bad_ip in ("192.168.1.10", "100.64.10.20"):
        fake_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (bad_ip, 443))]
        monkeypatch.setattr(ce.socket, "getaddrinfo", lambda *_a, _fi=fake_info, **_kw: _fi)
        with pytest.raises(ValueError, match="non-public IP"):
            ce.validate_public_http_url("https://internal.example.com/guideline")


def test_pinned_https_connection_connects_to_pinned_ip_with_original_sni(monkeypatch: pytest.MonkeyPatch) -> None:
    """_PinnedHTTPSConnection が検証済み IP へ直接接続しつつ TLS SNI には元のホスト名を使用すること。"""
    connected_addr: list[tuple[str, int]] = []
    wrapped_sni: list[str] = []

    fake_raw_sock = MagicMock()

    def fake_create_connection(addr, timeout=None):
        connected_addr.append(addr)
        return fake_raw_sock

    fake_ctx = MagicMock()

    def fake_wrap_socket(sock, server_hostname=None):
        wrapped_sni.append(server_hostname)
        return MagicMock()

    fake_ctx.wrap_socket.side_effect = fake_wrap_socket
    monkeypatch.setattr(ce.socket, "create_connection", fake_create_connection)
    monkeypatch.setattr(ce.ssl, "create_default_context", lambda: fake_ctx)

    conn = ce._PinnedHTTPSConnection("guide.example.com", 443, pinned_ip="93.184.216.34", timeout=10)
    conn.connect()

    assert connected_addr == [("93.184.216.34", 443)]
    assert wrapped_sni == ["guide.example.com"]


def _make_fake_http_response(status: int, headers: dict[str, str], body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    lower_headers = {k.lower(): v for k, v in headers.items()}
    resp.getheader.side_effect = lambda name, default=None: lower_headers.get(name.lower(), default)
    resp.read.return_value = body
    return resp


def test_fetch_url_text_blocks_oversized_and_incomplete_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    """fetch_url_text がサイズ超過および Content-Length 不一致（途中切断）のレスポンスを拒否すること。"""
    public_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    monkeypatch.setattr(ce.socket, "getaddrinfo", lambda *_a, **_kw: public_info)

    # 1) 上限超過レスポンスを拒否すること
    fake_conn_large = MagicMock()
    fake_conn_large.getresponse.return_value = _make_fake_http_response(
        200,
        {"Content-Type": "text/plain"},
        b"a" * 1025,
    )
    monkeypatch.setattr(ce, "_open_pinned_connection", lambda *_a, **_kw: fake_conn_large)

    txt, err = ce.fetch_url_text("https://example.com/large", max_bytes=1024)
    assert txt is None
    assert err is not None and "exceeded max size" in err

    # 2) Content-Length より短い途中切断レスポンスを不完全証跡として拒否すること
    fake_conn_short = MagicMock()
    fake_conn_short.getresponse.return_value = _make_fake_http_response(
        200,
        {"Content-Type": "text/plain", "Content-Length": "100"},
        b"truncated body",
    )
    monkeypatch.setattr(ce, "_open_pinned_connection", lambda *_a, **_kw: fake_conn_short)

    txt2, err2 = ce.fetch_url_text("https://example.com/partial", max_bytes=1024)
    assert txt2 is None
    assert err2 is not None and "incomplete response" in err2


def test_fetch_url_text_manual_redirect_skips_body_and_blocks_private_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """手動リダイレクトで中間 302 本文を読まずに閉じ、非公開 IP へのリダイレクトおよび上限超過を拒否すること。"""
    public_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    monkeypatch.setattr(ce.socket, "getaddrinfo", lambda *_a, **_kw: public_info)

    # 1) 302 -> http://127.0.0.1/secret へのリダイレクトを拒否し、中間本文 read() を呼ばないこと
    redirect_resp = _make_fake_http_response(302, {"Location": "http://127.0.0.1/secret"}, b"ignored")
    fake_conn = MagicMock()
    fake_conn.getresponse.return_value = redirect_resp
    monkeypatch.setattr(ce, "_open_pinned_connection", lambda *_a, **_kw: fake_conn)

    txt, err = ce.fetch_url_text("https://example.com/start")
    assert txt is None
    assert err is not None and "non-public IP" in err
    redirect_resp.read.assert_not_called()

    # 2) リダイレクト上限超過を拒否すること
    loop_resp = _make_fake_http_response(302, {"Location": "https://example.com/next"}, b"")
    fake_conn_loop = MagicMock()
    fake_conn_loop.getresponse.return_value = loop_resp
    monkeypatch.setattr(ce, "_open_pinned_connection", lambda *_a, **_kw: fake_conn_loop)

    txt_loop, err_loop = ce.fetch_url_text("https://example.com/start", max_redirects=2)
    assert txt_loop is None
    assert err_loop is not None and "too many redirects" in err_loop
    loop_resp.read.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected_provider"),
    [
        ("https://discord.com/api/webhooks/123/abc", "discord"),
        ("https://canary.discord.com/api/webhooks/123/abc", "discord"),
        ("https://discordapp.com/api/webhooks/123/abc", "discord"),
        ("https://hooks.slack.com/services/T0/B0/XX", "slack"),
        ("https://ntfy.sh/sample-topic", "ntfy"),
        ("https://sub.ntfy.sh/sample-topic", "ntfy"),
        # 偽装・接頭辞のみ一致ドメインは generic として扱われること
        ("https://evil-discord.com.attacker.example/hook", "generic"),
        ("https://discord.com.attacker.example/hook", "generic"),
        ("https://hooks.slack.com.attacker.example/hook", "generic"),
        ("https://fake-hooks.slack.com/hook", "generic"),
        ("https://ntfy.sh.attacker.example/topic", "generic"),
        ("https://ntfy.example.org/sample-topic", "generic"),
    ],
)
def test_detect_webhook_provider_strict_hostname_matching(url: str, expected_provider: str) -> None:
    """detect_webhook_provider が正規ドメインのみ判定し、部分一致・接頭辞偽装ホストを誤認しないこと。"""
    assert na.detect_webhook_provider(url) == expected_provider
