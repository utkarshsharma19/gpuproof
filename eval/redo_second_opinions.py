"""Re-run only the second opinions that failed (answers cut off by the old 500-token cap).
Keeps every first report as it was; rewrites data/verdicts.jsonl (a backup is kept next to it)."""
import json, shutil, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gpuproof import llm
from gpuproof.agent import get_second_opinion, load_verdicts
from gpuproof.synth import load_fleet
assert llm.live_enabled(), "GPUPROOF_LIVE=1 needed"
path = ROOT / "data" / "verdicts.jsonl"
shutil.copy(path, path.with_suffix(".jsonl.bak"))
fleet = {g["id"]: g for g in load_fleet(ROOT / "data" / "fleet.jsonl")}
v = load_verdicts(path)
todo = [k for k, r in v.items() if r.get("status") == "ok" and (r["report"].get("second_opinion") or {}).get("agree", True) is None]
print(len(todo), "second opinions to redo")
client = llm.make_client(llm.Budget())
def go(k):
    v[k]["report"]["second_opinion"] = get_second_opinion(client, fleet[k], v[k]["report"])
with ThreadPoolExecutor(4) as ex:
    list(ex.map(go, todo))
path.write_text("".join(json.dumps(r) + "\n" for r in v.values()))
print("still failed:", sum((v[k]["report"]["second_opinion"] or {}).get("agree", True) is None for k in todo), "spend $%.4f" % client.budget.spent)
