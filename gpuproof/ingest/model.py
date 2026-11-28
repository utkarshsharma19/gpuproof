"""Shared data model for every log format.

Parsers turn raw text into Samples (metrics at a point in time) and Events
(discrete errors such as an Xid). Nothing downstream knows which format a
value came from.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# Canonical metric names. Counters end in _total (monotonic, we take deltas).
METRICS = {
    "temp_c": "GPU temperature, C",
    "power_w": "power draw, W",
    "power_limit_w": "power limit, W",
    "util_pct": "GPU utilization, %",
    "thr_thermal": "thermal slowdown active (1/0)",
    "thr_power": "power-cap slowdown active (1/0)",
    "ecc_corr_total": "corrected ECC errors (counter)",
    "ecc_uncorr_total": "uncorrected ECC errors (counter)",
    "remapped_rows_total": "remapped memory rows (counter)",
    "pcie_width": "current PCIe link width",
    "pcie_replay_total": "PCIe replays (counter)",
}

# Xid codes that matter for health (NVIDIA Xid catalog).
XID_TEXT = {
    13: "Graphics engine exception",
    31: "GPU memory page fault",
    48: "Double bit ECC error",
    63: "Row remapping event recorded",
    64: "Row remapping failure",
    74: "NVLink error",
    79: "GPU has fallen off the bus",
    92: "High single-bit ECC error rate",
    94: "Contained ECC error",
    95: "Uncontained ECC error",
    119: "GSP RPC timeout",
    120: "GSP error",
}


class IngestError(ValueError):
    pass


@dataclass
class Sample:
    gpu: str                      # stable key within one log: uuid, bus id or index
    t: datetime
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class Event:
    gpu: str
    t: datetime
    xid: int | None
    msg: str


@dataclass
class ParseResult:
    fmt: str
    samples: list[Sample] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)   # gpu key -> model name
    warnings: list[str] = field(default_factory=list)
