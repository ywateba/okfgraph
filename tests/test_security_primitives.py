"""
Unit tests for S1 shared security primitives (`okfgraph.core.security`).
"""

from __future__ import annotations

import zipfile
from unittest.mock import MagicMock

import pytest

from okfgraph.core.security import (
    SecurityError,
    check_zip_archive_safety,
    ensure_within_directory,
    is_sensitive_file,
    redact_url,
    sanitize_rendered_html,
    stream_download_to_file,
    validate_outbound_url,
)


def test_ensure_within_directory_allows_inside_and_blocks_traversal(tmp_path):
    allowed = tmp_path / "workspace"
    allowed.mkdir()
    inside = allowed / "sub" / "file.txt"
    inside.parent.mkdir()
    inside.write_text("ok", encoding="utf-8")

    resolved = ensure_within_directory(str(inside), [str(allowed)])
    assert resolved.endswith("file.txt")

    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    with pytest.raises(SecurityError):
        ensure_within_directory(str(allowed / ".." / "secret.txt"), [str(allowed)])


def test_is_sensitive_file_detection():
    assert is_sensitive_file(".env") is True
    assert is_sensitive_file("subdir/.env.local") is True
    assert is_sensitive_file(".env.example") is False
    assert is_sensitive_file("project.yaml.bak") is True
    assert is_sensitive_file("/home/user/.ssh/id_rsa") is True
    assert is_sensitive_file("src/app/main.py") is False


def test_redact_url_strips_userinfo_and_sensitive_query_params():
    raw = "https://admin:supersecret@files.example.com/spec.docx?X-Amz-Signature=ABCDEF&version=2&token=xyz#frag"
    cleaned = redact_url(raw)
    assert "admin" not in cleaned
    assert "supersecret" not in cleaned
    assert "ABCDEF" not in cleaned
    assert "xyz" not in cleaned
    assert "version=2" in cleaned
    assert "#frag" not in cleaned


def test_validate_outbound_url_enforces_https_and_ssrf():
    # Plain HTTP without auth is allowed when private IPs are allowed
    validate_outbound_url("http://example.com/doc.txt", has_auth=False, allow_private_ips=True)

    # Plain HTTP WITH auth is rejected unless allow_insecure_http=True
    with pytest.raises(SecurityError):
        validate_outbound_url("http://example.com/doc.txt", has_auth=True)
    validate_outbound_url("http://example.com/doc.txt", has_auth=True, allow_insecure_http=True)

    # Unsupported scheme rejected
    with pytest.raises(SecurityError):
        validate_outbound_url("file:///etc/passwd")

    # Cloud metadata & loopback literal IPs blocked when allow_private_ips=False
    with pytest.raises(SecurityError):
        validate_outbound_url("http://169.254.169.254/latest/meta-data/", allow_private_ips=False)
    with pytest.raises(SecurityError):
        validate_outbound_url("https://127.0.0.1/internal", allow_private_ips=False)


def test_stream_download_to_file_enforces_byte_cap(tmp_path):
    resp = MagicMock()
    resp.headers = {}
    resp.iter_content.return_value = [b"a" * 600, b"b" * 600]

    dest = tmp_path / "oversized.bin"
    with pytest.raises(SecurityError):
        stream_download_to_file(resp, str(dest), max_bytes=1000)
    assert not dest.exists()


def test_check_zip_archive_safety_blocks_zip_slip_and_oversized(tmp_path):
    slip_zip = tmp_path / "slip.docx"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../../evil.txt", "boom")
    with pytest.raises(SecurityError):
        check_zip_archive_safety(str(slip_zip))

    big_zip = tmp_path / "bomb.docx"
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * 50000)
    with pytest.raises(SecurityError):
        check_zip_archive_safety(str(big_zip), max_uncompressed_bytes=10000)


def test_sanitize_rendered_html_strips_xss_and_preserves_mermaid():
    dirty = (
        '<h1>Title</h1>'
        '<script>alert("xss")</script>'
        '<img src="x" onerror="alert(1)">'
        '<a href="javascript:alert(2)">Bad Link</a>'
        '<div class="mermaid-diagram-card"><div class="mermaid">graph TD;\nA--&gt;B;</div></div>'
    )
    clean = sanitize_rendered_html(dirty)
    assert "<script" not in clean.lower()
    assert "alert(\"xss\")" not in clean
    assert "onerror" not in clean.lower()
    assert "javascript:" not in clean.lower()
    assert 'href="#"' in clean
    assert 'class="mermaid"' in clean
    assert "A--&gt;B;" in clean
