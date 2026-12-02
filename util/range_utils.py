"""HTTP Byte-Range chunk calculations for Telegram streaming."""

from __future__ import annotations


def select_chunk_size(req_length: int) -> int:
    """Pick a Telegram-aligned chunk size (divisor of 1 MB, multiple of 4 KB)
    so tiny browser/iOS Safari Range probes don't download a full 1 MB chunk.
    """
    if req_length <= 0:
        return 1024 * 1024
    if req_length <= 4096:
        return 4096
    if req_length <= 65536:
        return 65536
    if req_length <= 262144:
        return 262144
    return 1024 * 1024


def calculate_range_chunks(
    file_size: int,
    http_range: slice,
    chunk_size: int = 1024 * 1024,
) -> tuple[int, int, int, int, int, int, int, bool]:
    """Compute byte boundaries and aligned 1MB Telegram chunk parameters."""
    has_range = http_range.start is not None or http_range.stop is not None
    if file_size <= 0:
        return 0, -1, 0, 0, 0, 0, 0, has_range

    start = http_range.start
    stop = http_range.stop

    if start is not None and start < 0:
        from_bytes = max(0, file_size + start)
        until_bytes = file_size - 1
    else:
        from_bytes = 0 if start is None else start
        until_bytes = file_size - 1 if stop is None else min(stop - 1, file_size - 1)

    if from_bytes < 0 or from_bytes >= file_size or until_bytes < from_bytes:
        return from_bytes, until_bytes, 0, 0, 0, 0, 0, has_range

    offset = from_bytes - (from_bytes % chunk_size)
    first_part_cut = from_bytes - offset
    last_part_cut = until_bytes % chunk_size + 1
    req_length = until_bytes - from_bytes + 1
    part_count = (until_bytes // chunk_size) - (offset // chunk_size) + 1
    return (
        from_bytes,
        until_bytes,
        offset,
        first_part_cut,
        last_part_cut,
        req_length,
        part_count,
        has_range,
    )
