"""
Input validation and security layer for RAG Content Chunker.

Handles:
- Input size limits to prevent resource exhaustion
- Chunking parameter validation (size, overlap, strategy)
- Text sanitization (null bytes, control characters)
- Dataset ID format validation (prevent path traversal / injection)
- Field name validation (prevent injection via dataset_field)

This actor does NOT process user prompts through an LLM, so prompt
injection is not a direct risk. However, we still sanitize inputs
to prevent:
- Memory exhaustion from oversized payloads
- Unexpected behavior from control characters in text
- Injection via dataset_id or dataset_field parameters
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Tuple

from .fetcher import validate_file_url

# Hard limits
MAX_TEXT_LENGTH = 500_000  # 500K chars (~125K tokens)
MAX_CHUNK_SIZE = 8192     # tokens
MIN_CHUNK_SIZE = 64       # tokens
MAX_CHUNK_OVERLAP = 2048  # tokens
MAX_DATASET_ITEMS = 10_000  # max items to process from a dataset

VALID_STRATEGIES = {"recursive", "markdown", "sentence"}

# Apify dataset IDs are alphanumeric with possible hyphens/underscores
_DATASET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_~-]{0,63}$")

# Dataset field names: alphanumeric, underscores, dots (for nested access)
# Block anything that could be used for injection
_FIELD_NAME_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.]{0,63}$")

# Control characters to strip (keep newlines \n, tabs \t, carriage returns \r)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class ValidatedInput:
    """Validated and sanitized input ready for processing."""

    text: Optional[str]
    dataset_id: Optional[str]
    file_url: Optional[str]
    dataset_field: str
    strategy: str
    chunk_size: int
    chunk_overlap: int


def sanitize_text(text: str) -> str:
    """Remove dangerous control characters, preserve structure.

    Strips null bytes and non-printable control chars while keeping
    newlines, tabs, and carriage returns (needed for Markdown structure).
    """
    return _CONTROL_CHARS.sub("", text)


def validate_input(actor_input: dict) -> Tuple[Optional[ValidatedInput], Optional[str]]:
    """Validate and sanitize all input parameters.

    Returns:
        (ValidatedInput, None) on success.
        (None, error_message) on failure.
    """
    text = actor_input.get("text")
    dataset_id = actor_input.get("dataset_id")
    dataset_field = actor_input.get("dataset_field", "text")
    strategy = actor_input.get("strategy", "recursive")
    chunk_size = actor_input.get("chunk_size", 512)
    chunk_overlap = actor_input.get("chunk_overlap", 64)

    # --- Must have at least one input source ---
    has_text = text is not None and isinstance(text, str) and text.strip()
    has_dataset = dataset_id is not None and isinstance(dataset_id, str) and dataset_id.strip()

    raw_file_url = actor_input.get("file_url")
    has_file_url = (
        raw_file_url is not None
        and isinstance(raw_file_url, str)
        and raw_file_url.strip()
    )

    if not has_text and not has_dataset and not has_file_url:
        return None, (
            "No input provided. Supply one of:\n"
            "  • 'text' — direct text or Markdown content\n"
            "  • 'file_url' — HTTPS URL to a .txt or .md file\n"
            "  • 'dataset_id' — Apify dataset from a crawler"
        )

    # --- Validate and sanitize text ---
    if has_text:
        text = sanitize_text(text.strip())
        if len(text) > MAX_TEXT_LENGTH:
            return None, (
                f"Text exceeds maximum length of {MAX_TEXT_LENGTH:,} characters "
                f"({len(text):,} provided). Split your content into smaller batches "
                f"or use dataset_id for bulk processing."
            )
        if not text:
            return None, "Text is empty after sanitization."
    else:
        text = None

    # --- Validate dataset_id ---
    if has_dataset:
        dataset_id = dataset_id.strip()
        if not _DATASET_ID_PATTERN.match(dataset_id):
            return None, (
                f"Invalid dataset_id format: '{dataset_id}'. "
                f"Must be alphanumeric (with hyphens/underscores), 1-64 characters."
            )
    else:
        dataset_id = None

    # --- Validate file_url ---
    if has_file_url:
        file_url, url_err = validate_file_url(raw_file_url.strip())
        if url_err:
            return None, url_err
    else:
        file_url = None

    # --- Validate dataset_field ---
    if not isinstance(dataset_field, str):
        dataset_field = "text"
    dataset_field = dataset_field.strip()
    if not dataset_field:
        dataset_field = "text"
    if not _FIELD_NAME_PATTERN.match(dataset_field):
        return None, (
            f"Invalid dataset_field: '{dataset_field}'. "
            f"Must start with a letter or underscore, contain only "
            f"alphanumeric characters, underscores, or dots."
        )

    # --- Validate strategy ---
    if not isinstance(strategy, str):
        strategy = "recursive"
    strategy = strategy.strip().lower()
    if strategy not in VALID_STRATEGIES:
        return None, (
            f"Invalid strategy '{strategy}'. "
            f"Must be one of: {', '.join(sorted(VALID_STRATEGIES))}."
        )

    # --- Validate chunk_size ---
    if not isinstance(chunk_size, int):
        try:
            chunk_size = int(chunk_size)
        except (TypeError, ValueError):
            return None, f"chunk_size must be an integer, got '{chunk_size}'."
    if chunk_size < MIN_CHUNK_SIZE or chunk_size > MAX_CHUNK_SIZE:
        return None, (
            f"chunk_size must be between {MIN_CHUNK_SIZE} and {MAX_CHUNK_SIZE} tokens, "
            f"got {chunk_size}."
        )

    # --- Validate chunk_overlap ---
    if not isinstance(chunk_overlap, int):
        try:
            chunk_overlap = int(chunk_overlap)
        except (TypeError, ValueError):
            return None, f"chunk_overlap must be an integer, got '{chunk_overlap}'."
    if chunk_overlap < 0 or chunk_overlap > MAX_CHUNK_OVERLAP:
        return None, (
            f"chunk_overlap must be between 0 and {MAX_CHUNK_OVERLAP} tokens, "
            f"got {chunk_overlap}."
        )

    # --- Overlap must be less than chunk_size ---
    if chunk_overlap >= chunk_size:
        return None, (
            f"chunk_overlap ({chunk_overlap}) must be less than "
            f"chunk_size ({chunk_size})."
        )

    return ValidatedInput(
        text=text,
        dataset_id=dataset_id,
        file_url=file_url,
        dataset_field=dataset_field,
        strategy=strategy,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    ), None
