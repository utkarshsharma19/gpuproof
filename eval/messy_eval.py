"""Score "Drop in anything" on messy documents with a known answer key.

    GPUPROOF_LIVE=1 .venv/bin/python eval/messy_eval.py [--n 200] [--workers 4]

Writes eval/results_messy.json and a few sample documents to eval/messy_samples/.
Scores the full pipeline (reader + skeptic + code) and, from the same calls, reader + code alone.
"""
import argparse, json, random, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "eval"))
from gpuproof import llm, evidence as EV
from gpuproof.synth import load_fleet
from messy_docs import make_doc

ap = argparse.ArgumentParser(); ap.add_argument("--n", type=int, default=200); ap.add_argument("--workers", type=int, default=4)
ap.add_argument("--seed", type=int, default=11)
ap.add_argument("--faulty", type=float, default=0.0, help="share of documents about GPUs with ECC errors or remapped rows")
ap.add_argument("--out", default="results_messy.json"); a = ap.parse_args()
assert llm.live_enabled(), "GPUPROOF_LIVE=1 needed"
rng = random.Random(a.seed)
fleet = [g for g in load_fleet(ROOT / "data" / "fleet.jsonl") if g["model"] in EV.FIELDS or True]
kinds = ["screenshot", "photo", "smi_q", "dmesg", "pdf"]
docs = []
for i in range(a.n):
    kind = kinds[i % len(kinds)]
    faulty = [g for g in fleet if any(d["ecc_uncorr"] or d["remapped_rows"] for d in g["days"])]
    pool = [g for g in fleet if g["events"]] if kind == "dmesg" else (faulty if rng.random() < a.faulty else fleet)
    g = rng.choice(pool)
    docs.append((g, make_doc(g, kind, rng.random() < 0.45, rng)))
samples = ROOT / "eval" / ("messy_samples" if a.out == "results_messy.json" else "messy_samples_heldout"); samples.mkdir(exist_ok=True)
for g, d in docs[:10]:
    (samples / f"{d['gpu_id']}_{d['kind']}{'_LIE-' + d['lie'] if d['lie'] else '_honest'}_{d['filename']}").write_bytes(d["data"])
client = llm.make_client(llm.Budget())
start_spend = client.budget.spent

def run(item):
    g, d = item
    t0 = time.time()
    try:
        res = EV.check_document(client, g, EV.content_parts(d["mime"], d["data"], d["filename"]))
        return d, res, None, time.time() - t0
    except Exception as e:
        return d, None, f"{type(e).__name__}: {str(e)[:200]}", time.time() - t0

t0 = time.time()
with ThreadPoolExecutor(a.workers) as ex:
    out = list(ex.map(run, docs))
rows = []
for d, res, err, sec in out:
    row = {"gpu_id": d["gpu_id"], "kind": d["kind"], "lie": d["lie"], "error": err, "seconds": round(sec, 1)}
    if res:
        final = res["verdict"] == "mismatch"
        reader_only = any(c["code_status"] == "contradicted" and c["found_by"] == "reader" for c in res["claims"])
        lie_caught = bool(d["lie"]) and any(c["status"] == "contradicted" and c["field"] == d["lie"] or
                                            (d["lie"] == "gpu_model" and c["field"] in ("gpu_model", "memory_gb") and c["status"] == "contradicted")
                                            for c in res["claims"])
        row |= {"verdict": res["verdict"], "flagged": final, "flagged_reader_only": reader_only, "lie_caught_right_field": lie_caught,
                "counts": res["counts"], "skeptic_rejected": sum(c["skeptic"] == "rejected" for c in res["claims"]),
                "skeptic_found": sum(c["found_by"] == "skeptic" for c in res["claims"]),
                "claims": [{k: c[k] for k in ("field", "value", "status", "code_status", "skeptic", "found_by")} for c in res["claims"]]}
    rows.append(row)

def score(rs, key):
    ok = [r for r in rs if r.get("error") is None]
    lies = [r for r in ok if r["lie"]]; honest = [r for r in ok if not r["lie"]]
    pct = lambda x, n: round(100 * x / n, 1) if n else None
    return {"docs": len(ok), "lies": len(lies), "honest": len(honest),
            "lie_recall_pct": pct(sum(r[key] for r in lies), len(lies)),
            "false_accusation_pct": pct(sum(r[key] for r in honest), len(honest)),
            "accuracy_pct": pct(sum(r[key] == bool(r["lie"]) for r in ok), len(ok))}

res = {"model": client.model, "n": len(rows), "errors": sum(r["error"] is not None for r in rows),
       "seconds": round(time.time() - t0, 1), "spend_usd": round(client.budget.spent - start_spend, 4),
       "with_skeptic": score(rows, "flagged"), "reader_only": score(rows, "flagged_reader_only"),
       "lie_caught_right_field_pct": None, "by_kind": {}, "by_lie": {}, "rows": rows}
ok_lies = [r for r in rows if r.get("error") is None and r["lie"]]
res["lie_caught_right_field_pct"] = round(100 * sum(r["lie_caught_right_field"] for r in ok_lies) / max(1, len(ok_lies)), 1)
for k in kinds:
    res["by_kind"][k] = score([r for r in rows if r["kind"] == k], "flagged") | {"reader_only": score([r for r in rows if r["kind"] == k], "flagged_reader_only")}
for lie in sorted({r["lie"] for r in rows if r["lie"]}):
    rs = [r for r in rows if r["lie"] == lie and r.get("error") is None]
    res["by_lie"][lie] = {"docs": len(rs), "caught": sum(r["flagged"] for r in rs)}
res["skeptic_rejections"] = sum(r.get("skeptic_rejected", 0) for r in rows)
res["skeptic_additions"] = sum(r.get("skeptic_found", 0) for r in rows)
(ROOT / "eval" / a.out).write_text(json.dumps(res, indent=1, default=str))
print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=1))
