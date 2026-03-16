"""Tests for validation.py — file_url input mode and priority order."""
import pytest
from src.agent.validation import validate_input


BASE_VALID = {
    "text": "Sample text content for testing purposes.",
    "strategy": "recursive",
    "chunk_size": 512,
    "chunk_overlap": 64,
}


def test_text_mode_valid():
    result, err = validate_input(BASE_VALID)
    assert err is None
    assert result.text == BASE_VALID["text"]
    assert result.file_url is None
    assert result.dataset_id is None


def test_file_url_mode_valid():
    inp = {
        "file_url": "https://api.apify.com/v2/key-value-stores/abc123/records/doc.txt",
        "strategy": "recursive",
    }
    result, err = validate_input(inp)
    assert err is None
    assert result.file_url == inp["file_url"]
    assert result.text is None


def test_file_url_invalid_http_rejected():
    inp = {"file_url": "http://example.com/file.txt"}
    _, err = validate_input(inp)
    assert err is not None
    assert "https" in err.lower()


def test_file_url_private_ip_rejected():
    inp = {"file_url": "https://10.0.0.1/file.txt"}
    _, err = validate_input(inp)
    assert err is not None


def test_no_input_fails():
    _, err = validate_input({})
    assert err is not None
    assert "input" in err.lower()


def test_dataset_id_present_with_file_url():
    inp = {
        "dataset_id": "abc123",
        "file_url": "https://example.com/file.txt",
    }
    result, err = validate_input(inp)
    assert err is None
    assert result.dataset_id == "abc123"
    assert result.file_url is not None


def test_file_url_with_text_both_stored():
    inp = {
        "file_url": "https://example.com/file.txt",
        "text": "Some direct text",
    }
    result, err = validate_input(inp)
    assert err is None
    assert result.file_url is not None
    assert result.text is not None
