"""Generic JSON lines, for any tool you script yourself.

One object per line: {"time": "...", "gpu": "0", "name": "RTX 4090", <canonical metrics>...}
or an event: {"time": "...", "gpu": "0", "xid": 79, "msg": "..."}.
Canonical metric names are in ingest/model.py METRICS. Unknown keys are ignored.
"""
from __future__ import annotations

import json

from ..model import METRICS, XID_TEXT, Event, ParseResult, Sample
from ..registry import register
from .common import num, parse_time


@register
class JsonLines:
    name = "jsonl"
    description = "JSON lines with canonical metric names (see METRICS) or xid events"

    def sniff(self, head: str) -> float:
        first = next((l for l in head.splitlines() if l.strip()), "")
        try:
            obj = json.loads(first)
        except ValueError:
            return 0.0
        return 0.8 if isinstance(obj, dict) and ("time" in obj or "t" in obj) else 0.0

    def parse(self, text: str) -> ParseResult:
        res = ParseResult(self.name)
        for i, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except ValueError:
                res.warnings.append(f"line {i}: not JSON")
                continue
            if not isinstance(o, dict):
                continue
            t = parse_time(o.get("time", o.get("t")))
            if t is None:
                res.warnings.append(f"line {i}: no time")
                continue
            gpu = str(o.get("gpu", "0"))
            if o.get("name"):
                res.names[gpu] = str(o["name"])[:80]
            if o.get("xid") is not None:
                xid = int(o["xid"])
                res.events.append(Event(gpu, t, xid, f"Xid {xid}: {o.get('msg') or XID_TEXT.get(xid, 'GPU error')}"[:200]))
                continue
            m = {k: v for k in METRICS if (v := num(o.get(k))) is not None}
            if m:
                res.samples.append(Sample(gpu, t, m))
        return res
