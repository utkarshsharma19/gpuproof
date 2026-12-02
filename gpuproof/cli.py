"""python -m gpuproof.cli generate | scan | eval | spend"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import evaluate, load_verdicts, scan
from .llm import MODEL_ID, ROOT, Budget, make_client, make_compare_client
from .synth import generate, load_fleet, write_fleet

DATA = Path(os.environ.get("GPUPROOF_DATA_DIR", ROOT / "data"))
FLEET = DATA / "fleet.jsonl"


def verdicts_path(mock: bool) -> Path:
    # Mock results never mix with real ones; each model keeps its own file.
    if mock:
        return DATA / "verdicts_mock.jsonl"
    if MODEL_ID == "muse-ember-1.0":
        return DATA / "verdicts.jsonl"
    return DATA / f"verdicts_{MODEL_ID}.jsonl"


def main(argv=None):
    p = argparse.ArgumentParser(prog="gpuproof")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="make the synthetic fleet")
    g.add_argument("-n", type=int, default=2000)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--clusters", type=int, default=10)
    s = sub.add_parser("scan", help="analyze GPUs with Ember (resumable)")
    s.add_argument("--limit", type=int)
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--no-second-opinion", action="store_true")
    s.add_argument("--mock", action="store_true", help="force the offline mock")
    s.add_argument("--live", action="store_true", help="really call Muse Ember (costs money)")
    s.add_argument("--sample", type=int, metavar="N",
                   help="scan N random GPUs into a fresh file (data/verdicts_sample.jsonl) and score them; for demos")
    s.add_argument("--compare", action="store_true",
                   help="use the comparison model (COMPARE_* in .env) instead of Ember")
    e = sub.add_parser("eval", help="score verdicts against hidden truth")
    e.add_argument("--mock", action="store_true")
    e.add_argument("--file", help="verdicts file to score (default: Ember's)")
    sub.add_parser("compare", help="side-by-side accuracy of every verdicts file")
    sub.add_parser("spend", help="show real spend so far")
    sub.add_parser("migrate-to-pg", help="copy the local SQLite database and files into DATABASE_URL (Postgres)")
    sub.add_parser("seed-users", help="create demo owner/renter/admin accounts (passwords to data/demo_accounts.txt)")
    sub.add_parser("fetch-prices", help="refresh real GPU rental prices from GetDeploying (CC BY 4.0)")
    sub.add_parser("fetch-ipdata", help="refresh cloud / data-centre IP ranges (official cloud lists + IPtoASN, public domain)")
    a = p.parse_args(argv)

    if a.cmd == "fetch-ipdata":
        from . import ipowner
        print(ipowner.fetch(), "->", ipowner.SEED)
        return

    if a.cmd == "fetch-prices":
        from . import prices
        n = prices.fetch()
        print(f"saved {n} weekly price rows to {prices.SEED}  (source: {prices.ATTRIBUTION['text']}, {prices.ATTRIBUTION['url']})")
        return

    if a.cmd == "generate":
        from .clusters import generate_clusters
        fleet = generate(a.n, a.seed)
        clusters, cgpus = generate_clusters(a.clusters, a.seed + 4)
        fleet += cgpus
        write_fleet(FLEET, fleet)
        write_fleet(DATA / "clusters.jsonl", clusters)
        print(f"wrote {len(clusters)} synthetic clusters ({len(cgpus)} GPUs) to {DATA / 'clusters.jsonl'}")
        from collections import Counter
        mix = Counter(f"{x['truth']['fault']}/{x['truth']['verdict']}" for x in fleet)
        print(f"wrote {len(fleet)} synthetic GPUs to {FLEET} (seed {a.seed})")
        for k, v in sorted(mix.items()):
            print(f"  {k:20s} {v}")
        return

    if a.cmd == "migrate-to-pg":
        from .store import Store
        url = os.environ.get("DATABASE_URL", "")
        if not url.startswith("postgres"):
            sys.exit("Set DATABASE_URL to a postgres:// URL")
        src = Store(DATA / "app.db")
        # import files into the SQLite docs table first (same logic the server uses)
        os.environ["GPUPROOF_DB"] = str(DATA / "app.db"); os.environ["GPUPROOF_SCHEDULER"] = "0"
        import importlib, gpuproof.server  # noqa: F401  (runs the one-time file import)
        dst = Store(url)
        tables = [r["name"] for r in src.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            rows = src.q(f"SELECT * FROM {t}")
            if not rows:
                continue
            cols = list(rows[0])
            dst.execute(f"DELETE FROM {t}")
            for r in rows:
                dst.execute(f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(r[c] for c in cols))
            if "id" in cols and isinstance(rows[0]["id"], int):
                dst.execute(f"SELECT setval(pg_get_serial_sequence('{t}','id'), (SELECT MAX(id) FROM {t}))")
            print(f"  {t}: {len(rows)} rows")
        return

    if a.cmd == "seed-users":
        import secrets
        from .store import Store
        st = Store(Path(os.environ.get("GPUPROOF_DB", DATA / "app.db")))
        lines = []
        for name, role, ref in (("demo-owner", "owner", "owner-042"), ("demo-renter", "renter", None),
                                ("admin", "admin", None)):
            if st.get_user_by_name(name):
                print(f"{name} already exists, skipped")
                continue
            pw = secrets.token_urlsafe(12)
            st.create_user(name, pw, role, ref)
            lines.append(f"{name}\t{role}\t{pw}")
        if lines:
            out = DATA / "demo_accounts.txt"
            with out.open("a") as f:
                f.write("\n".join(lines) + "\n")
            os.chmod(out, 0o600)
            print(f"created {len(lines)} accounts; passwords are in {out} (gitignored, owner-only)")
        return

    if a.cmd == "spend":
        b = Budget()
        print(json.dumps({"limit_usd": b.limit, **b.state}, indent=2))
        return

    if a.cmd == "scan":
        if a.compare:
            client = make_compare_client()
            budget = client.budget
            out = DATA / f"verdicts_compare_{client.model.replace('/', '_')}.jsonl"
            print(f"comparison model {client.model} (free tier, rate limited); Ember results are not touched")
            stats = scan(client, load_fleet(FLEET), out, a.limit, a.workers, not a.no_second_opinion)
            print(json.dumps(stats, indent=2))
            return
        if a.live:
            os.environ["GPUPROOF_LIVE"] = "1"
        budget = Budget()
        client = make_client(budget, force_mock=a.mock)
        if client.is_mock and not a.mock:
            print("Using the free mock. Add --live to call Muse Ember.")
        if not client.is_mock and a.limit is None:
            print("Full live run. Make sure a --limit 20 smoke test passed first.")
        print(f"budget limit ${budget.limit:.2f}, spent so far ${budget.spent:.4f}")
        if a.sample:
            import random
            from .agent import evaluate, load_verdicts
            out = DATA / "verdicts_sample.jsonl"
            out.unlink(missing_ok=True)
            pick = random.sample(load_fleet(FLEET), a.sample)
            before = budget.spent
            stats = scan(client, pick, out, None, a.workers, not a.no_second_opinion)
            ev = evaluate(pick, load_verdicts(out))
            print(f"\n{ev['parsed_ok']} GPUs in {stats['seconds']} s for ${budget.spent - before:.4f} "
                  f"(${(budget.spent - before) / max(ev['parsed_ok'], 1):.5f} per GPU)")
            print(f"exact verdict {ev['exact_verdict_pct']}%  fault recall {ev['fault_recall_pct']}%  "
                  f"false alarms {ev['false_alarm_pct']}%")
            print(f"cited values checked {ev['evidence_checked']}, removed by code {ev['evidence_dropped']}")
            return
        stats = scan(client, load_fleet(FLEET), verdicts_path(client.is_mock), a.limit,
                     a.workers, not a.no_second_opinion)
        print(json.dumps(stats, indent=2))
        if not client.is_mock and budget.state["calls"]:
            st = budget.state
            n = max(st["by_task"].get("analyze", {}).get("calls", 0), 1)
            per = st["spent_usd"] / n
            print(f"avg per GPU (incl. second opinions): ${per:.6f}; "
                  f"projected 2,000 GPUs: ${per * 2000:.3f}")
            print(f"avg tokens per call: in {st['prompt_tokens'] / st['calls']:.0f}, "
                  f"out {st['completion_tokens'] / st['calls']:.0f}, "
                  f"cached {st['cached_tokens'] / st['calls']:.0f}")
        return

    if a.cmd == "compare":
        compare_all()
        return

    if a.cmd == "eval":
        mock = a.mock or not (DATA / "verdicts.jsonl").exists()
        path = Path(a.file) if a.file else verdicts_path(mock)
        res = evaluate(load_fleet(FLEET), load_verdicts(path))
        is_mock = path.name == "verdicts_mock.jsonl"
        print(f"eval of {path.name}{'  (MOCK: says nothing about real models)' if is_mock else ''}")
        conf = res.pop("confusion_truth_by_pred")
        print(json.dumps(res, indent=2))
        print("confusion (rows = truth, cols = predicted):")
        cols = list(conf)
        print("            " + " ".join(f"{c:>8s}" for c in cols))
        for t, row in conf.items():
            print(f"  {t:9s} " + " ".join(f"{row[c]:8d}" for c in cols))


def compare_all():
    fleet = load_fleet(FLEET)
    keys = ["scanned", "failure_rate_pct", "exact_verdict_pct", "within_one_pct",
            "fault_recall_pct", "false_alarm_pct", "evidence_dropped_pct"]
    print(f"{'file':42s} " + " ".join(f"{k[:12]:>12s}" for k in keys))
    for f in sorted(DATA.glob("verdicts*.jsonl")):
        r = evaluate(fleet, load_verdicts(f))
        # Only compare on GPUs every file has, or numbers are not comparable.
        print(f"{f.name:42s} " + " ".join(f"{str(r[k]):>12s}" for k in keys))


if __name__ == "__main__":
    sys.exit(main())
