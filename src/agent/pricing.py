"""
Pricing utility for RAG Content Chunker.

Uses Pay-Per-Event (PPE) model: charges per chunk produced.
This aligns with Apify's recommended pricing for AI/MCP-compatible actors.

Rate: $0.0005 per chunk (i.e., $0.50 per 1,000 chunks).
- A typical 10-page website produces ~50-100 chunks.
- Cost for that: $0.025-$0.05.
"""

PER_CHUNK_RATE = 0.0005  # $0.50 per 1,000 chunks


def calculate_billing(total_chunks: int) -> dict:
    """Calculate billing based on number of chunks produced.

    Returns:
        dict: {
            'total_chunks': int,
            'amount': float,
            'rate_per_chunk': float,
        }
    """
    amount = round(total_chunks * PER_CHUNK_RATE, 6)
    return {
        "total_chunks": total_chunks,
        "amount": amount,
        "rate_per_chunk": PER_CHUNK_RATE,
    }
