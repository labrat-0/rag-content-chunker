"""
Main entrypoint for RAG Content Chunker Apify Actor.

Supports three input modes (priority: dataset_id > file_url > text):
1. Dataset chaining: User provides a dataset_id from a previous actor run
   (e.g., Website Content Crawler). Each dataset item is chunked.
2. File URL: User provides a URL to a file; content is fetched and chunked.
3. Direct text: User provides text/Markdown in the 'text' field.

Output: Flat dataset of chunk objects, each with metadata and token counts.
"""

import asyncio
import logging
import time
from typing import Any, Dict, List

from apify import Actor

from .chunker import chunk_text
from .fetcher import fetch_file_content
from .pricing import calculate_billing
from .validation import validate_input, MAX_DATASET_ITEMS

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _get_nested_field(item: dict, field_path: str) -> str:
    """Safely extract a nested field using dot notation.

    E.g., field_path='metadata.content' -> item['metadata']['content']
    Returns empty string if the path doesn't resolve.
    """
    parts = field_path.split(".")
    current = item
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return ""
    return str(current) if current is not None else ""


async def _process_text(
    text: str,
    strategy: str,
    chunk_size: int,
    chunk_overlap: int,
    source_url: str = "",
    page_title: str = "",
) -> List[dict]:
    """Chunk a single text and return list of chunk dicts."""
    result = chunk_text(
        text=text,
        strategy=strategy,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        source_url=source_url,
        page_title=page_title,
    )
    return [c.to_dict() for c in result.chunks]


async def _process_file_url(
    file_url: str,
    strategy: str,
    chunk_size: int,
    chunk_overlap: int,
) -> List[dict]:
    """Fetch a file from a URL and chunk its content."""
    logger.info("Fetching file from URL: %s", file_url)
    text, fetch_err = await fetch_file_content(file_url)
    if fetch_err:
        raise ValueError(fetch_err)

    logger.info("Fetched %d chars from %s", len(text), file_url)

    return await _process_text(
        text=text,
        strategy=strategy,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        source_url=file_url,
    )


async def _process_dataset(
    dataset_id: str,
    dataset_field: str,
    strategy: str,
    chunk_size: int,
    chunk_overlap: int,
) -> List[dict]:
    """Load items from an Apify dataset and chunk each one."""
    all_chunks: List[dict] = []
    items_processed = 0

    try:
        dataset = await Actor.open_dataset(id=dataset_id)
        list_result = await dataset.get_data(limit=MAX_DATASET_ITEMS)
        items = list_result.items if list_result else []
    except Exception as exc:
        logger.error("Failed to open dataset '%s': %s", dataset_id, exc)
        raise ValueError(
            f"Could not load dataset '{dataset_id}'. "
            f"Verify the dataset ID exists and this actor has access to it."
        ) from exc

    if not items:
        raise ValueError(
            f"Dataset '{dataset_id}' is empty or contains no items."
        )

    logger.info(
        "Processing %d items from dataset '%s' (field: '%s')",
        len(items),
        dataset_id,
        dataset_field,
    )

    for item in items:
        text = _get_nested_field(item, dataset_field)
        if not text or not text.strip():
            continue

        # Extract metadata from common crawler output fields
        source_url = ""
        page_title = ""
        if isinstance(item, dict):
            source_url = str(item.get("url", item.get("sourceUrl", "")))
            page_title = str(item.get("title", item.get("pageTitle", "")))

        chunks = await _process_text(
            text=text,
            strategy=strategy,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            source_url=source_url,
            page_title=page_title,
        )
        all_chunks.extend(chunks)
        items_processed += 1

    logger.info(
        "Processed %d items, produced %d chunks.",
        items_processed,
        len(all_chunks),
    )

    return all_chunks


async def main() -> None:
    async with Actor:
        actor_input: Dict[str, Any] = await Actor.get_input() or {}

        # --- Validate all inputs ---
        validated, error = validate_input(actor_input)
        if error:
            await Actor.fail(error)
            return

        start_time = time.time()

        try:
            # --- Route to correct input mode (priority: dataset_id > file_url > text) ---
            if validated.dataset_id:
                logger.info("Mode: dataset chaining (dataset_id=%s)", validated.dataset_id)
                chunk_dicts = await _process_dataset(
                    dataset_id=validated.dataset_id,
                    dataset_field=validated.dataset_field,
                    strategy=validated.strategy,
                    chunk_size=validated.chunk_size,
                    chunk_overlap=validated.chunk_overlap,
                )
            elif validated.file_url:
                logger.info("Mode: file URL (%s)", validated.file_url)
                chunk_dicts = await _process_file_url(
                    file_url=validated.file_url,
                    strategy=validated.strategy,
                    chunk_size=validated.chunk_size,
                    chunk_overlap=validated.chunk_overlap,
                )
            else:
                logger.info("Mode: direct text input (%d chars)", len(validated.text))
                chunk_dicts = await _process_text(
                    text=validated.text,
                    strategy=validated.strategy,
                    chunk_size=validated.chunk_size,
                    chunk_overlap=validated.chunk_overlap,
                )

        except ValueError as exc:
            await Actor.fail(str(exc))
            return
        except Exception as exc:
            logger.exception("Unexpected error during chunking: %s", exc)
            await Actor.fail(f"Internal error: {type(exc).__name__}. Check logs.")
            return

        duration = round(time.time() - start_time, 3)

        if not chunk_dicts:
            await Actor.fail("No chunks produced. Input may be empty or too short.")
            return

        # --- Calculate billing ---
        billing = calculate_billing(len(chunk_dicts))

        # --- Push each chunk as a separate dataset item ---
        # This makes the output directly consumable by Pinecone/Qdrant
        # integration actors and LangChain/LlamaIndex document loaders.
        for chunk in chunk_dicts:
            await Actor.push_data(chunk)

        # --- Push a summary item ---
        await Actor.push_data(
            {
                "_summary": True,
                "total_chunks": len(chunk_dicts),
                "total_tokens": sum(c.get("token_count", 0) for c in chunk_dicts),
                "strategy": validated.strategy,
                "chunk_size": validated.chunk_size,
                "chunk_overlap": validated.chunk_overlap,
                "processing_time": duration,
                "billing": billing,
            }
        )

        logger.info(
            "Done: %d chunks, %d tokens, %.3fs, $%.4f",
            len(chunk_dicts),
            sum(c.get("token_count", 0) for c in chunk_dicts),
            duration,
            billing["amount"],
        )


if __name__ == "__main__":
    asyncio.run(main())
