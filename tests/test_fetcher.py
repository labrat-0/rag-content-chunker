"""Tests for fetcher.py — URL validation and content extraction."""
import pytest
from src.agent.fetcher import validate_file_url, extract_text_from_response


# --- validate_file_url ---

def test_valid_apify_kv_url():
    url = "https://api.apify.com/v2/key-value-stores/abc123/records/file.txt"
    result, err = validate_file_url(url)
    assert err is None
    assert result == url


def test_valid_generic_https_url():
    result, err = validate_file_url("https://example.com/docs/file.md")
    assert err is None


def test_rejects_http():
    _, err = validate_file_url("http://example.com/file.txt")
    assert err is not None
    assert "https" in err.lower()


def test_rejects_localhost():
    for bad in ["https://localhost/file.txt", "https://127.0.0.1/file.txt"]:
        _, err = validate_file_url(bad)
        assert err is not None, f"Expected rejection for: {bad}"


def test_rejects_private_10_range():
    _, err = validate_file_url("https://10.0.0.1/file.txt")
    assert err is not None


def test_rejects_private_192_168_range():
    _, err = validate_file_url("https://192.168.1.1/data.txt")
    assert err is not None


def test_rejects_private_172_16_range():
    _, err = validate_file_url("https://172.16.0.1/data.txt")
    assert err is not None


def test_rejects_link_local():
    _, err = validate_file_url("https://169.254.169.254/latest/meta-data/")
    assert err is not None


def test_rejects_credentials_in_url():
    _, err = validate_file_url("https://user:pass@example.com/file.txt")
    assert err is not None
    assert "credential" in err.lower()


def test_rejects_too_long_url():
    _, err = validate_file_url("https://example.com/" + "a" * 2048)
    assert err is not None
    assert "length" in err.lower()


def test_rejects_empty_url():
    _, err = validate_file_url("")
    assert err is not None


def test_rejects_ftp_scheme():
    _, err = validate_file_url("ftp://example.com/file.txt")
    assert err is not None


# --- extract_text_from_response ---

def test_extract_plain_text():
    content = b"Hello world"
    result, err = extract_text_from_response(content, "text/plain; charset=utf-8")
    assert err is None
    assert result == "Hello world"


def test_extract_markdown():
    content = b"# Title\n\nSome content"
    result, err = extract_text_from_response(content, "text/markdown")
    assert err is None
    assert "# Title" in result


def test_extract_html_strips_tags():
    content = b"<html><body><h1>Title</h1><p>Content here.</p></body></html>"
    result, err = extract_text_from_response(content, "text/html")
    assert err is None
    assert "Title" in result
    assert "Content here" in result
    assert "<h1>" not in result


def test_extract_octet_stream_as_utf8():
    content = "Plain text as bytes".encode("utf-8")
    result, err = extract_text_from_response(content, "application/octet-stream")
    assert err is None
    assert "Plain text" in result


def test_extract_rejects_pdf():
    _, err = extract_text_from_response(b"%PDF-1.4 binary data", "application/pdf")
    assert err is not None
    assert "not supported" in err.lower()


def test_extract_latin1_fallback():
    content = "Caf\xe9 au lait".encode("latin-1")  # valid latin-1, invalid UTF-8
    result, err = extract_text_from_response(content, "text/plain")
    assert err is None
    assert "Caf" in result
