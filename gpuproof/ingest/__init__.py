"""Generic GPU log ingester.

    parse_any(text)            -> ParseResult   (format auto-detected by the registry)
    build_records(results,...) -> [GPU record]  (one per GPU, synthetic: false)

Formats: nvidia-smi CSV, DCGM exporter, kernel Xid log, sFlow (host-sflow NVML), JSON lines.
Add one by dropping a @register class into ingest/parsers/.
"""
from .aggregate import build_records
from .model import METRICS, IngestError, ParseResult
from .registry import formats, parse_any
from .parsers import dcgm_prom, jsonl, kernel_xid, nvsmi_csv, sflow  # noqa: F401  (registers parsers)


def ingest(files: list[str], *, owner_ref: str, **meta) -> list[dict]:
    return build_records([parse_any(t) for t in files], owner_ref=owner_ref, meta=meta)


def to_record(text: str, *, owner_ref: str, **meta) -> dict:
    """Single file, single GPU convenience."""
    return ingest([text], owner_ref=owner_ref, **meta)[0]


__all__ = ["METRICS", "IngestError", "ParseResult", "build_records", "formats", "ingest",
           "parse_any", "to_record"]
