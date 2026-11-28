"""Kernel log Xid lines: `journalctl -k -o short-iso` or `dmesg -T`.

Example: 2026-11-28T10:00:00+0000 host kernel: NVRM: Xid (PCI:0000:3b:00): 79, pid=..., GPU has fallen off the bus.
"""
from __future__ import annotations

import re

from ..model import XID_TEXT, Event, ParseResult
from ..registry import register
from .common import parse_time

XID = re.compile(r"NVRM: Xid \((PCI:[0-9a-fA-F:.]+)\):\s*(\d+)(?:,\s*(.*))?")
ISO = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|Z)?)")
DMESG_T = re.compile(r"^\[(\w{3} \w{3} +\d+ \d{2}:\d{2}:\d{2} \d{4})\]")


@register
class KernelXid:
    name = "kernel-xid"
    description = "Kernel log lines with NVRM Xid errors (journalctl -k -o short-iso, dmesg -T)"

    def sniff(self, head: str) -> float:
        return 0.9 if "NVRM: Xid" in head else 0.0

    def parse(self, text: str) -> ParseResult:
        res = ParseResult(self.name)
        for line in text.splitlines():
            m = XID.search(line)
            if not m:
                continue
            ts = ISO.match(line) or DMESG_T.match(line)
            t = parse_time(ts.group(1).replace("  ", " ")) if ts else None
            if t is None:
                res.warnings.append("Xid line without a usable timestamp skipped (use -o short-iso or dmesg -T)")
                continue
            xid = int(m.group(2))
            detail = (m.group(3) or "").split(",")[-1].strip().rstrip(".")
            msg = f"Xid {xid}: {XID_TEXT.get(xid, detail or 'GPU error')}"
            res.events.append(Event(m.group(1), t, xid, msg))
        return res
