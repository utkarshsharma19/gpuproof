# GPUProof

Buy or rent used GPUs, with a checked health report on every listing.

Buying a used or rented GPU today is a gamble. You can't easily tell whether a card runs hot, is losing memory, or has dropped off the bus. GPUProof has an AI agent on Meta's Muse Ember read each GPU's last 7 days of telemetry, its error log, its age and its SLA. The agent returns a verdict (healthy, watch, risky, failing) along with the exact numbers behind each claim. **Code then checks every one of those numbers against the raw data.** Any number that doesn't match is dropped and never shown.

When someone rents a GPU, the owner and the renter each write network rules in plain English. Ember turns the text into structured rules. Code finds conflicts between the two sets, the owner's rules win, and the system proposes a narrower rule the owner would accept.

## Data honesty

**All GPUs, owners and prices in the demo are synthetic.** The fleet is generated with a fixed seed and has faults injected on purpose, with a hidden answer key used only for scoring. Price history is simulated. Every page shows a banner saying so. Nothing is bought, rented or applied to any real machine.

## How Ember is used

| Task | Calls | What code does around it |
|---|---|---|
| Health analysis | 1 per GPU | Checks every cited value (`dN.field`, `En`, `age_months`, `power_on_hours`) against the data, within 0.51 or 1%. Drops unsupported claims. If a bad verdict has no supported issue, lowers it to watch. Warranty status is computed in code. |
| Second opinion | 1 per non-healthy GPU | Saves the disagreement and shows it in the report. |
| Rule parsing | 1 per party | Validates against a strict schema and retries once if the output is bad. |
| Conflict explanation | 1 per rule check | The overlap check and the fix come from code. Ember only words them in plain English. |

## Cost and accuracy

_Filled in after the live run (tasks T1 to T3)._

| Measure | Value |
|---|---|
| GPUs scanned | |
| Total Ember spend | |
| Fault recall | |
| Exact verdict | |
| Within one level | |
| Unverified evidence shown to users | 0% (enforced in code) |

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
source .venv/bin/activate
export MODEL_API_KEY=...            # leave unset to use the offline mock (tests only)
export GPUPROOF_BUDGET_USD=8.00     # hard stop; spend is saved in traces/spend.json

python -m gpuproof.cli generate -n 2000
python -m gpuproof.cli scan --limit 20   # always smoke test first
python -m gpuproof.cli scan              # full run, resumable
python -m gpuproof.cli eval
python -m gpuproof.cli spend
python -m pytest -q
uvicorn gpuproof.server:app              # open http://localhost:8000
```

The server loads data once at startup, so restart it after a scan. If only mock results exist, the page shows a red "TEST MODE" banner.

## Budget guard

Before every request, `Budget.reserve()` adds up a worst-case cost (input characters divided by 3, plus the full output cap). If that would push total spend past the limit, the call is refused. Real usage is recorded after each call and saved to disk, so the limit holds across runs. Every call is logged to `traces/trace.jsonl` with its prompt, response, tokens and cost.

## Layout

```
gpuproof/llm.py     Ember client, budget guard, trace log
gpuproof/synth.py   synthetic fleet with injected faults
gpuproof/agent.py   analysis prompt, evidence check, second opinion, scan, eval
gpuproof/rules.py   rule parsing, overlap check, conflicts, effective policy
gpuproof/market.py  simulated 30-day prices
gpuproof/server.py  API
gpuproof/mock.py    offline fake model for tests only
web/index.html      the page
```

## References

Fault types and field names follow public NVIDIA material: Xid 79 (fallen off the bus), Xid 48 (double-bit ECC error), Xid 63 (row remapping), and the DCGM ECC counters. The fault mix was informed by published studies of GPU failures in large clusters. None of their data is used here.
