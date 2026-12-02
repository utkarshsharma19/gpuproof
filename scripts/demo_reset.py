"""Put the demo back to its starting state before a recording. Safe to run any time; touches only demo data.

    .venv/bin/python scripts/demo_reset.py

- removes earlier document checks for gpu-00106, so the video starts at version 1
- clears the renter's network rules on the demo rental and gives it a fresh 24-hour window
- makes sure the over-temperature demo alert is open (fires it through the real pipeline if not)
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
db = sqlite3.connect(ROOT / "data" / "app.db")
n = db.execute("DELETE FROM docs WHERE kind='evidence' AND body LIKE ?", ('%"gpu_id": "gpu-00106"%',)).rowcount
db.execute("UPDATE rentals SET renter_rules='[]', renter_text='', activated=?, hours=24, total=rate*24 WHERE id='rent-2a9c397764'",
           (time.time() - 7200,))
open_alerts = db.execute("SELECT count(*) FROM alerts WHERE status='open' AND rule='over_temp'").fetchone()[0]
db.commit()
db.close()
print(f"removed {n} document checks for gpu-00106; demo rental reset")
if not open_alerts:
    subprocess.run([str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/demo_alert.py")], env=os.environ | {"GPUPROOF_LIVE": "1"}, check=False)
else:
    print("demo alert already open")
print("ready")
