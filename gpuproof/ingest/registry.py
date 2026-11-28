"""Parser interface and registry with format auto-detection.

Add a format: write a class with `name`, `sniff(head) -> float` and
`parse(text) -> ParseResult`, decorate it with @register. Nothing else changes.
"""
from __future__ import annotations

from typing import Protocol

from .model import IngestError, ParseResult

MAX_BYTES = 5_000_000


class Parser(Protocol):
    name: str
    description: str

    def sniff(self, head: str) -> float:
        """0.0 = not my format, 1.0 = certainly mine. Looks only at the first few KB."""

    def parse(self, text: str) -> ParseResult: ...


_REGISTRY: dict[str, Parser] = {}


def register(cls):
    inst = cls()
    _REGISTRY[inst.name] = inst
    return cls


def formats() -> list[dict]:
    return [{"name": p.name, "description": p.description} for p in _REGISTRY.values()]


def detect(text: str) -> Parser:
    head = text[:8192]
    scored = sorted(((p.sniff(head), p.name) for p in _REGISTRY.values()), reverse=True)
    if not scored or scored[0][0] < 0.5:
        raise IngestError("Unknown log format. Supported: " + ", ".join(_REGISTRY))
    return _REGISTRY[scored[0][1]]


def parse_any(text: str, fmt: str | None = None) -> ParseResult:
    if len(text.encode()) > MAX_BYTES:
        raise IngestError("File too large (max 5 MB).")
    if "\x00" in text[:4096]:
        raise IngestError("Binary file; upload a text log.")
    if fmt:
        if fmt not in _REGISTRY:
            raise IngestError(f"Unknown format {fmt!r}.")
        parser = _REGISTRY[fmt]
    else:
        parser = detect(text)
    res = parser.parse(text)
    if not res.samples and not res.events:
        raise IngestError(f"No usable data found in this {parser.name} log.")
    return res
