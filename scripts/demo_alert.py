"""Fire one demo alert through the real alert pipeline, for walkthroughs and the video.

Demo GPUs do not send live data, so nothing ever trips an alert on them. This opens an over-temperature
alert on the GPU of an active rental, exactly as the monitor would (alert record, automatic incident on
the rental, Ember explanation for owner and renter). The detail text says it is a demo alert.

    python scripts/demo_alert.py [rental_id]
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("GPUPROOF_SCHEDULER", "0")
os.environ["GPUPROOF_MONITOR_SYNC"] = "1"          # explain now, in this process
import gpuproof.server as srv                         # noqa: E402
from gpuproof import monitor                          # noqa: E402

rid = sys.argv[1] if len(sys.argv) > 1 else None
rental = srv.STORE.q("SELECT * FROM rentals WHERE status='active'" + (" AND id=?" if rid else "") + " LIMIT 1",
                     (rid,) if rid else (), one=True)
if not rental:
    sys.exit("No active rental found.")
sla = srv.STORE.q("SELECT * FROM slas WHERE rental_id=? LIMIT 1", (rental["id"],), one=True)
terms = json.loads(sla["terms"]) if sla else {}
limit = terms.get("max_temp_c", 88)
f = monitor._f("GPU over temperature", "critical",
               f"Demo alert for the walkthrough: temp_max 94 C in the last batch, above the {limit} C limit in this rental's SLA.",
               ["temp_max=94", f"sla.max_temp_c={limit}"], sla_breach=True)
srv._alert_upsert(rental["gpu_id"], "over_temp", f, dict(rental), terms)
a = srv.STORE.q("SELECT id, ai FROM alerts WHERE gpu_id=? AND rule='over_temp' ORDER BY opened DESC LIMIT 1", (rental["gpu_id"],), one=True)
print("alert", a["id"], "on", rental["gpu_id"], "rental", rental["id"])
print("AI:", (json.loads(a["ai"]) if a["ai"] else {}).get("model"))
