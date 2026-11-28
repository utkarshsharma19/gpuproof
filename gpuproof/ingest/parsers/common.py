"""Small helpers shared by parsers."""
from __future__ import annotations

import re
from datetime import datetime, timezone

_TS_FORMATS = ("%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f",
               "%Y-%m-%d %H:%M:%S", "%a %b %d %H:%M:%S %Y")


def parse_time(v) -> datetime | None:
    """ISO 8601, nvidia-smi style, dmesg -T style, or unix seconds/ms. Returns naive UTC."""
    if v is None:
        return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"\d{9,13}(\.\d+)?", v.strip())):
        x = float(v)
        if x > 1e11:
            x /= 1000
        return datetime.fromtimestamp(x, tz=timezone.utc).replace(tzinfo=None)
    s = str(v).strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d
    except ValueError:
        pass
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def num(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s or "n/a" in s.lower() or "not supported" in s.lower():
        return None
    m = re.match(r"^-?\d+(\.\d+)?", s)
    return float(m.group(0)) if m else None
