"""Bounded line framing for a Codex event stream (issue #3870).

Pure standard-library helper: no process, file, network or environment access.
"""

from __future__ import annotations

from typing import Iterable, Iterator, MutableMapping, Optional

SKIPPED_KEY = "skipped"


def iter_event_lines(
    chunks: Iterable[bytes],
    max_line_bytes: int,
    stats: Optional[MutableMapping[str, int]] = None,
) -> Iterator[bytes]:
    """Yield each complete line (without its newline) from byte chunks.

    Only the newline byte (0x0A) ends a line. A line longer than
    ``max_line_bytes`` is skipped whole and counted in ``stats["skipped"]``
    (when ``stats`` is given). Memory held is at most ``max_line_bytes`` plus
    one chunk. A final line without a newline is yielded.
    """
    if isinstance(max_line_bytes, bool) or not isinstance(max_line_bytes, int) or max_line_bytes < 0:
        raise ValueError("max_line_bytes must be a non-negative int")
    if stats is not None:
        stats.setdefault(SKIPPED_KEY, 0)

    buf = bytearray()
    skipping = False
    pending = False  # any byte seen since the last newline

    for chunk in chunks:
        view = memoryview(chunk)
        pos = 0
        size = len(view)
        while pos < size:
            nl = chunk.find(b"\n", pos)
            end = size if nl < 0 else nl
            seg_len = end - pos
            if seg_len:
                pending = True
            if not skipping:
                if len(buf) + seg_len > max_line_bytes:
                    skipping = True
                    buf.clear()
                else:
                    buf += view[pos:end]
            if nl < 0:
                break
            if skipping:
                if stats is not None:
                    stats[SKIPPED_KEY] += 1
            else:
                yield bytes(buf)
            buf.clear()
            skipping = False
            pending = False
            pos = nl + 1

    if skipping:
        if stats is not None:
            stats[SKIPPED_KEY] += 1
    elif pending and buf:
        yield bytes(buf)
