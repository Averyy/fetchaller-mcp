"""Cut JSON answers kept so that their later parts come from the same document.

This is not a cache of the address: a read without ``offset`` always goes to the
site and keeps its own copy beside the others, so only ``Cache-Control:
no-store`` stops keeping it.
"""

import time
import zlib
from collections import OrderedDict


def document_check(document: bytes) -> str:
    """The CRC-32 a ``next_offset`` carries to name the document it points into."""
    return f"{zlib.crc32(document):08x}"


class PartStore:
    """Documents by address and check, bounded per document and in all, dropped when unread."""

    def __init__(self, ttl: float = 300, max_document: int = 50 * 1024 * 1024, max_total: int = 64_000_000):
        self.ttl = ttl
        self.max_document = max_document
        self.max_total = max_total
        self._documents: OrderedDict[tuple[str, str], tuple[bytes, float, float]] = OrderedDict()

    def get(self, address: str, check: str | None = None) -> bytes | None:
        """The kept document (without ``check``, the newest); reading it gives it another ``ttl`` seconds."""
        self._expire()
        if check is None:
            kept = {key: arrived for key, (_, _, arrived) in self._documents.items() if key[0] == address}
            if not kept:
                return None
            check = max(kept, key=kept.__getitem__)[1]
        if (address, check) not in self._documents:
            return None
        document, _, arrived = self._documents.pop((address, check))
        self._documents[address, check] = (document, time.monotonic() + self.ttl, arrived)
        return document

    def put(self, address: str, document: bytes, cache_control: str | None = None) -> None:
        key = (address, document_check(document))
        self._documents.pop(key, None)
        self._expire()
        directives = {part.partition("=")[0].strip().lower() for part in (cache_control or "").split(",")}
        if "no-store" in directives or len(document) > min(self.max_document, self.max_total):
            return
        while sum(len(held) for held, _, _ in self._documents.values()) + len(document) > self.max_total:
            self._documents.popitem(last=False)
        now = time.monotonic()
        self._documents[key] = (document, now + self.ttl, now)

    def _expire(self) -> None:
        now = time.monotonic()
        for key in [key for key, (_, expires, _) in self._documents.items() if expires <= now]:
            del self._documents[key]
