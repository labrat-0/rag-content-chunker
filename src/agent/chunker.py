"""
Core chunking engine for RAG Content Chunker.

Provides multiple text splitting strategies optimized for RAG pipelines:
- recursive: Split on paragraphs -> sentences -> words (general purpose)
- markdown: Split on Markdown headers, preserving document structure
- sentence: Split on sentence boundaries (best for conversational content)

All strategies are token-aware using tiktoken (cl100k_base encoding,
compatible with OpenAI text-embedding-3-small/large and GPT-4).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import List, Optional

import tiktoken

# cl100k_base is used by text-embedding-3-small, text-embedding-3-large,
# and GPT-4/GPT-4o. This ensures chunk sizes align with embedding models.
_ENCODING = tiktoken.get_encoding("cl100k_base")

# Precompiled regex patterns
_SENTENCE_BOUNDARY = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z\u00C0-\u024F\u0400-\u04FF\u4E00-\u9FFF])"
)
_PARAGRAPH_BOUNDARY = re.compile(r"\n\s*\n")
_MARKDOWN_HEADER = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
_WHITESPACE_NORMALIZE = re.compile(r"[ \t]+")


def _count_tokens(text: str) -> int:
    """Count tokens using cl100k_base encoding."""
    return len(_ENCODING.encode(text, disallowed_special=()))


def _chunk_id(text: str, index: int, source_url: str = "") -> str:
    """Generate a deterministic, collision-resistant chunk ID.

    Uses SHA-256 of (source_url + chunk_index + first 200 chars) truncated
    to 16 hex chars. Deterministic so re-running produces the same IDs,
    enabling incremental updates in vector DBs.
    """
    payload = f"{source_url}|{index}|{text[:200]}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class Chunk:
    """A single chunk of text with metadata."""

    chunk_id: str
    chunk_index: int
    text: str
    token_count: int
    source_url: str = ""
    page_title: str = ""
    section_heading: str = ""

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "chunk_index": self.chunk_index,
            "text": self.text,
            "token_count": self.token_count,
            "source_url": self.source_url,
            "page_title": self.page_title,
            "section_heading": self.section_heading,
        }


@dataclass
class ChunkResult:
    """Result of a chunking operation."""

    chunks: List[Chunk] = field(default_factory=list)
    total_chunks: int = 0
    total_tokens: int = 0
    source_url: str = ""
    strategy: str = ""

    def to_dict(self) -> dict:
        return {
            "total_chunks": self.total_chunks,
            "total_tokens": self.total_tokens,
            "source_url": self.source_url,
            "strategy": self.strategy,
            "chunks": [c.to_dict() for c in self.chunks],
        }


def _split_text_recursive(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
) -> List[str]:
    """Split text recursively: paragraphs -> sentences -> words.

    Tries the largest separator first. If any resulting piece exceeds
    chunk_size tokens, it falls through to the next separator level.
    """
    separators = [
        _PARAGRAPH_BOUNDARY,  # double newlines (paragraphs)
        _SENTENCE_BOUNDARY,   # sentence boundaries
        re.compile(r"\s+"),   # whitespace (words)
    ]
    return _recursive_split(text, separators, chunk_size, chunk_overlap)


def _recursive_split(
    text: str,
    separators: list,
    chunk_size: int,
    chunk_overlap: int,
) -> List[str]:
    """Inner recursive splitting logic."""
    if not text.strip():
        return []

    token_count = _count_tokens(text)
    if token_count <= chunk_size:
        return [text.strip()] if text.strip() else []

    if not separators:
        # Last resort: hard cut by tokens
        return _hard_split_by_tokens(text, chunk_size, chunk_overlap)

    separator = separators[0]
    remaining_separators = separators[1:]

    parts = separator.split(text)
    parts = [p for p in parts if p and p.strip()]

    if len(parts) <= 1:
        # This separator didn't help, try next level
        return _recursive_split(text, remaining_separators, chunk_size, chunk_overlap)

    # Merge parts into chunks that fit within chunk_size
    return _merge_parts(parts, remaining_separators, chunk_size, chunk_overlap)


def _merge_parts(
    parts: List[str],
    remaining_separators: list,
    chunk_size: int,
    chunk_overlap: int,
) -> List[str]:
    """Merge split parts into chunks respecting token limits."""
    chunks: List[str] = []
    current_parts: List[str] = []
    current_tokens = 0

    for part in parts:
        part_tokens = _count_tokens(part)

        if part_tokens > chunk_size:
            # This part is too big even alone; flush current, then sub-split
            if current_parts:
                chunks.append("\n\n".join(current_parts).strip())
                current_parts = []
                current_tokens = 0
            sub_chunks = _recursive_split(
                part, remaining_separators, chunk_size, chunk_overlap
            )
            chunks.extend(sub_chunks)
            continue

        if current_tokens + part_tokens > chunk_size and current_parts:
            # Adding this part would exceed limit; flush current chunk
            chunks.append("\n\n".join(current_parts).strip())

            # Handle overlap: keep trailing parts that fit in overlap budget
            overlap_parts: List[str] = []
            overlap_tokens = 0
            for prev_part in reversed(current_parts):
                prev_tokens = _count_tokens(prev_part)
                if overlap_tokens + prev_tokens > chunk_overlap:
                    break
                overlap_parts.insert(0, prev_part)
                overlap_tokens += prev_tokens

            current_parts = overlap_parts
            current_tokens = overlap_tokens

        current_parts.append(part)
        current_tokens += part_tokens

    if current_parts:
        merged = "\n\n".join(current_parts).strip()
        if merged:
            chunks.append(merged)

    return chunks


def _hard_split_by_tokens(
    text: str, chunk_size: int, chunk_overlap: int
) -> List[str]:
    """Last-resort split: cut by token boundaries."""
    tokens = _ENCODING.encode(text, disallowed_special=())
    chunks: List[str] = []
    start = 0

    while start < len(tokens):
        end = min(start + chunk_size, len(tokens))
        chunk_tokens = tokens[start:end]
        chunk_text = _ENCODING.decode(chunk_tokens).strip()
        if chunk_text:
            chunks.append(chunk_text)
        start = end - chunk_overlap if end < len(tokens) else end

    return chunks


def _split_text_markdown(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
) -> List[tuple[str, str]]:
    """Split Markdown by headers, preserving section context.

    Returns list of (section_heading, section_text) tuples.
    Sections that exceed chunk_size are recursively sub-split.
    """
    # Find all header positions
    headers = list(_MARKDOWN_HEADER.finditer(text))

    if not headers:
        # No headers found; fall back to recursive splitting
        plain_chunks = _split_text_recursive(text, chunk_size, chunk_overlap)
        return [("", chunk) for chunk in plain_chunks]

    sections: List[tuple[str, str]] = []

    # Content before first header
    pre_header = text[: headers[0].start()].strip()
    if pre_header:
        sections.append(("", pre_header))

    for i, header_match in enumerate(headers):
        heading = header_match.group(2).strip()
        section_start = header_match.start()
        section_end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        section_text = text[section_start:section_end].strip()

        section_tokens = _count_tokens(section_text)
        if section_tokens <= chunk_size:
            sections.append((heading, section_text))
        else:
            # Section too large; sub-split the body (everything after the header line)
            header_line_end = header_match.end()
            body = text[header_line_end:section_end].strip()
            sub_chunks = _split_text_recursive(body, chunk_size, chunk_overlap)
            for sub_chunk in sub_chunks:
                sections.append((heading, sub_chunk))

    return sections


def _split_text_sentence(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
) -> List[str]:
    """Split text on sentence boundaries only."""
    sentences = _SENTENCE_BOUNDARY.split(text)
    sentences = [s.strip() for s in sentences if s.strip()]

    if not sentences:
        return [text.strip()] if text.strip() else []

    chunks: List[str] = []
    current_sentences: List[str] = []
    current_tokens = 0

    for sentence in sentences:
        sent_tokens = _count_tokens(sentence)

        if sent_tokens > chunk_size:
            # Single sentence exceeds limit; flush and hard-split it
            if current_sentences:
                chunks.append(" ".join(current_sentences).strip())
                current_sentences = []
                current_tokens = 0
            hard_chunks = _hard_split_by_tokens(sentence, chunk_size, chunk_overlap)
            chunks.extend(hard_chunks)
            continue

        if current_tokens + sent_tokens > chunk_size and current_sentences:
            chunks.append(" ".join(current_sentences).strip())

            # Overlap: keep trailing sentences
            overlap_sents: List[str] = []
            overlap_tokens = 0
            for prev_sent in reversed(current_sentences):
                prev_tokens = _count_tokens(prev_sent)
                if overlap_tokens + prev_tokens > chunk_overlap:
                    break
                overlap_sents.insert(0, prev_sent)
                overlap_tokens += prev_tokens

            current_sentences = overlap_sents
            current_tokens = overlap_tokens

        current_sentences.append(sentence)
        current_tokens += sent_tokens

    if current_sentences:
        merged = " ".join(current_sentences).strip()
        if merged:
            chunks.append(merged)

    return chunks


def chunk_text(
    text: str,
    strategy: str = "recursive",
    chunk_size: int = 512,
    chunk_overlap: int = 64,
    source_url: str = "",
    page_title: str = "",
) -> ChunkResult:
    """Main entry point: chunk text using the specified strategy.

    Args:
        text: The content to chunk.
        strategy: One of 'recursive', 'markdown', 'sentence'.
        chunk_size: Target chunk size in tokens (cl100k_base).
        chunk_overlap: Overlap between consecutive chunks in tokens.
        source_url: Source URL for metadata (passed through to output).
        page_title: Page title for metadata (passed through to output).

    Returns:
        ChunkResult with list of Chunk objects and summary stats.
    """
    if not text or not text.strip():
        return ChunkResult(strategy=strategy, source_url=source_url)

    # Normalize whitespace within lines (preserve newlines for structure)
    text = _WHITESPACE_NORMALIZE.sub(" ", text)

    chunks_out: List[Chunk] = []

    if strategy == "markdown":
        sections = _split_text_markdown(text, chunk_size, chunk_overlap)
        for i, (heading, chunk_text_str) in enumerate(sections):
            if not chunk_text_str.strip():
                continue
            cid = _chunk_id(chunk_text_str, i, source_url)
            token_count = _count_tokens(chunk_text_str)
            chunks_out.append(
                Chunk(
                    chunk_id=cid,
                    chunk_index=i,
                    text=chunk_text_str,
                    token_count=token_count,
                    source_url=source_url,
                    page_title=page_title,
                    section_heading=heading,
                )
            )
    elif strategy == "sentence":
        raw_chunks = _split_text_sentence(text, chunk_size, chunk_overlap)
        for i, chunk_text_str in enumerate(raw_chunks):
            if not chunk_text_str.strip():
                continue
            cid = _chunk_id(chunk_text_str, i, source_url)
            token_count = _count_tokens(chunk_text_str)
            chunks_out.append(
                Chunk(
                    chunk_id=cid,
                    chunk_index=i,
                    text=chunk_text_str,
                    token_count=token_count,
                    source_url=source_url,
                    page_title=page_title,
                )
            )
    else:
        # Default: recursive
        raw_chunks = _split_text_recursive(text, chunk_size, chunk_overlap)
        for i, chunk_text_str in enumerate(raw_chunks):
            if not chunk_text_str.strip():
                continue
            cid = _chunk_id(chunk_text_str, i, source_url)
            token_count = _count_tokens(chunk_text_str)
            chunks_out.append(
                Chunk(
                    chunk_id=cid,
                    chunk_index=i,
                    text=chunk_text_str,
                    token_count=token_count,
                    source_url=source_url,
                    page_title=page_title,
                )
            )

    total_tokens = sum(c.token_count for c in chunks_out)

    return ChunkResult(
        chunks=chunks_out,
        total_chunks=len(chunks_out),
        total_tokens=total_tokens,
        source_url=source_url,
        strategy=strategy,
    )
