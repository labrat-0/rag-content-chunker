"""Tests for chunker.py — strategy correctness and refactored loop."""
import pytest
from src.agent.chunker import chunk_text, Chunk, ChunkResult


SAMPLE_MARKDOWN = """\
# Introduction

This is the introduction section with enough text to form a meaningful chunk.

## Section One

This section covers topic one in detail. It has multiple sentences. The content
continues here with more explanation.

## Section Two

This section covers topic two. More content follows here with additional context.
"""

SAMPLE_PROSE = (
    "The quick brown fox jumps over the lazy dog. "
    "This is a second sentence with more content. "
    "A third sentence follows with even more text here. "
) * 10  # repeat to get past chunk_size


def test_chunk_text_recursive_returns_chunk_result():
    result = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    assert isinstance(result, ChunkResult)
    assert result.total_chunks > 0
    assert result.strategy == "recursive"


def test_chunk_text_recursive_all_chunks_are_chunk_instances():
    result = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    for chunk in result.chunks:
        assert isinstance(chunk, Chunk)


def test_chunk_text_recursive_chunk_indexes_are_sequential():
    result = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    for i, chunk in enumerate(result.chunks):
        assert chunk.chunk_index == i


def test_chunk_text_markdown_sets_section_heading():
    result = chunk_text(SAMPLE_MARKDOWN, strategy="markdown", chunk_size=256, chunk_overlap=32)
    assert result.total_chunks > 0
    headings = [c.section_heading for c in result.chunks]
    assert any(h for h in headings)


def test_chunk_text_sentence_no_section_heading():
    result = chunk_text(SAMPLE_PROSE, strategy="sentence", chunk_size=64, chunk_overlap=8)
    for chunk in result.chunks:
        assert chunk.section_heading == ""


def test_chunk_text_all_strategies_have_token_counts():
    for strategy in ("recursive", "markdown", "sentence"):
        result = chunk_text(SAMPLE_PROSE, strategy=strategy, chunk_size=64, chunk_overlap=8)
        for chunk in result.chunks:
            assert chunk.token_count > 0


def test_chunk_text_total_tokens_matches_sum():
    result = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    assert result.total_tokens == sum(c.token_count for c in result.chunks)


def test_chunk_text_chunk_ids_are_deterministic():
    r1 = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    r2 = chunk_text(SAMPLE_PROSE, strategy="recursive", chunk_size=64, chunk_overlap=8)
    assert [c.chunk_id for c in r1.chunks] == [c.chunk_id for c in r2.chunks]


def test_chunk_text_empty_input_returns_empty_result():
    result = chunk_text("", strategy="recursive")
    assert result.total_chunks == 0
    assert result.chunks == []


def test_chunk_text_whitespace_only_returns_empty_result():
    result = chunk_text("   \n\n   ", strategy="recursive")
    assert result.total_chunks == 0


def test_chunk_text_source_url_propagated():
    result = chunk_text(
        SAMPLE_PROSE, strategy="recursive", chunk_size=64,
        source_url="https://example.com/doc"
    )
    for chunk in result.chunks:
        assert chunk.source_url == "https://example.com/doc"


def test_chunk_text_unknown_strategy_falls_back_to_recursive():
    result = chunk_text(SAMPLE_PROSE, strategy="unknown_xyz", chunk_size=64, chunk_overlap=8)
    assert result.total_chunks > 0
