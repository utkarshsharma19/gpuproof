# GPUProof

**Rent or buy used GPUs with proof of their health.**

Buying or renting a used GPU today is a gamble: you can't easily tell whether a card runs hot, is losing memory, or keeps dropping off the bus, and GPU marketplaces mostly promise nothing. GPUProof fixes the trust problem with three things:

1. **Signed data from the machine itself.** A small agent on the owner's machine reads `nvidia-smi`, signs every batch with the machine's own key, and chains it to the last one, so nothing can be edited, dropped or replayed.
2. **An AI health report that can't make numbers up.** Meta Muse Ember, the app's main model, reads the data and writes a verdict. **Code checks every number it cites against the raw readings**, and removes anything that doesn't match.
3. **Agreements measured from the same data.** Uptime, temperature limits and service credits in each rental's SLA are measured from the signed data, the alert records, and the network's own view of the machine (sFlow, through FlowMind).

> **Demo video (3 min):** https://www.loom.com/share/1497d7ab6bc64c219f3877087ea9227d

> **Muse Ember Hackathon:** what Ember did and what it cost is in **[docs/EMBER_REPORT.md](docs/EMBER_REPORT.md)**; the rules checklist, what was built during the hackathon, and the demo script are in [docs/SUBMISSION.md](docs/SUBMISSION.md).

> **Status: working prototype in test mode.** Payments use Stripe **test** keys only (live keys are refused in code), so no real money moves. Listings marked "demo" are synthetic sample data. Market rates are real. Real GPUs are listed only after passing every check below.

---

## Contents

- [Screenshots](#screenshots)
- [How it works](#how-it-works)
- [What makes a listing trustworthy](#what-makes-a-listing-trustworthy)
- [Network witness (FlowMind)](#network-witness-flowmind)
- [Renter access](#renter-access)
- [Monitoring and alerts](#monitoring-and-alerts)
- [SLA documents](#sla-documents)
- [How the AI is used](#how-the-ai-is-used)
- [Payments](#payments)
- [Data sources and credits](#data-sources-and-credits)
- [Architecture](#architecture)
- [Run it locally](#run-it-locally)
- [Deploy (free tier)](#deploy-free-tier)
- [Configuration](#configuration)
- [The agent](#the-agent)
- [Security and privacy](#security-and-privacy)
- [Known limits](#known-limits)

The full per-user technical and UI flows, data inventory and security model are in [docs/SYSTEM_FLOWS.md](docs/SYSTEM_FLOWS.md).

---

## Screenshots

| | |
|---|---|
| ![Landing](docs/screenshots/01-landing.png) Landing page for visitors | ![Market](docs/screenshots/02-market.png) Market: demo listings and real cloud rates |
| ![Health report](docs/screenshots/03-health-report.png) Muse Ember health report; each cited reading checked by code | ![Evidence dropped](docs/screenshots/04-evidence-dropped.png) Code removed 2 citations that did not match; the second opinion disagrees, shown openly |
| ![Rental](docs/screenshots/05-rental.png) Renter's rental: access, GPUs, readiness check | ![SLA](docs/screenshots/06-sla-document.png) SLA document, measured from the same data |
| ![Alert](docs/screenshots/07-renter-alert.png) Live alert explained by Ember for owner and renter | ![Owner fleet](docs/screenshots/08-owner-fleet.png) Owner's fleet with health per GPU |
| ![Network security](docs/screenshots/09-owner-network-security.png) Owner's network rules in plain English | ![Advisor](docs/screenshots/10-ai-advisor.png) AI advisor reads the owner's setup and proposes settings |
| ![Cluster](docs/screenshots/11-cluster.png) Cluster view, node by node | ![Admin](docs/screenshots/12-admin-spend.png) Admin: audit log and Ember spend |
| ![Drop in anything](docs/screenshots/13-drop-in-anything.png) Drop in anything: a seller's phone photo read by Ember, re-checked by an Ember skeptic, compared with signed data by code | ![Document history](docs/screenshots/14-document-history.png) Document history: v2 contradicts v1 (ECC count went down, model changed), explained by Ember |

Screenshots are regenerated with `python scripts/screenshots.py` (needs `pip install playwright` and the demo accounts).

---

## How it works

**Owners (lending or selling GPUs)**

1. Create an owner account and enrol a machine: download the agent (one Python file), run `keygen`, paste the public key.
2. Run `collect --push` on the machine. Signed batches stream to GPUProof; consistency checks run on every batch.
3. Run a health check. The AI writes the report; code verifies it.
4. Confirm you own the machine (or lease physical hardware whose contract allows renting it out).
5. **Connect your network**: one click gives you a FlowMind edge key; run the edge collector and `hsflowd`.
6. Run `serve` as root so renters get real SSH access.
7. Set price, SLA and network security rules. Optionally group machines into clusters or pool GPUs with other owners.

The owner page shows a checklist; a GPU appears in the market only when every step is done.

**Renters and buyers**

1. Browse verified GPUs: health report, trust level, live price compared with real cloud rates.
2. Rent: an SLA is drafted from the GPU's own data. Edit it like a PDF form, sign it. Pay in Stripe test mode.
3. Add your SSH **public** key. You get `ssh r1a2b3c@<machine>`; log in with your own private key. No passwords are ever exchanged.
4. Watch live readings, network traffic and alerts during the rental. Downtime and credits are measured, not argued about.
5. Buying instead: offer → inspection snapshot → escrow → shipping → delivery check (the agent on the new machine must report the same GPU) → payout.

---

## What makes a listing trustworthy

**Trust levels** (shown on every GPU)

| Level | Name | What it proves |
|---|---|---|
| L0 | Unsigned | Nothing. Uploaded logs only; never listed. |
| L1 | Signed | Each batch is signed by the machine's Ed25519 key and hash-chained. |
| L2 | Consistent | Timestamps, counters and signals agree with each other and with the GPU model. |
| L3 | Challenged | The GPU solved a surprise exact matrix-multiply test fast enough for its class, within 30 days. |
| L4 | Hardware-attested | AMD SEV-SNP or Intel TDX plus NVIDIA attestation prove the agent runs untouched in a protected VM next to a genuine GPU. Re-checked every 12 hours. |

**Listing requirements** (all must pass): ownership statement · agent installed · signed telemetry (L1) · consistency checks (L2) · reported within 7 days · health report not failing · price and SLA set · **network witness seen within 24 hours** (when FlowMind is configured). Rentals also need the access agent online.

**Who owns the machine?** Software can't prove ownership, so the owner makes a logged legal statement, and GPUProof checks for cases it can catch:

- **On the machine** (agent `capabilities`): hosted notebooks (Colab, Kaggle, SageMaker Studio Lab), GPU clouds (RunPod, Vast.ai, Paperspace, Lightning, Modal), cloud hardware IDs (AWS, Google Cloud, Azure, Oracle, DigitalOcean and more), a cloud **metadata service** answering (catches unknown and small clouds), the cloud-init datasource, cloud network cards (Amazon ENA, Google gVNIC), and internet traffic routed through a tunnel or VPN.
- **On the server**: the address each agent connects from, and the address renters SSH to, are matched **locally** against the clouds' published IP ranges and the IPtoASN ownership table (no IP is sent to any third party). Any network whose registered name says hosting/server/VPS/cloud/datacenter is flagged.
- **Result**: cloud and notebook machines can only be **test machines**; data-centre and tunnelled machines go to an **admin review queue**.

**Hardware protection (level 4)**: the agent reports whether the machine *could* be protected (H100 or newer, SEV-SNP or TDX). Listings show *Protected*, *Capable, not protected* or *Not capable*. `scripts/protect.sh` walks an owner through enabling it (dry run by default; not yet tested on real confidential hardware).

---

## Network witness (FlowMind)

> FlowMind is the author's earlier open-source project (started April 2026) and is used here as a dependency. The hackathon changes to it are only on its branch `fix/local-stack-sflow-rt`; GPUProof's side of the integration was built during the hackathon.

GPUProof's agent runs on the owner's machine, so in principle the owner controls it. [FlowMind](https://github.com/utkarshsharma19/SFlow-MCP-Server) adds a second, independent view: sFlow from the hosts (`hsflowd`) or, better, from the switches themselves.

```
 owner's site                                   hosted
 ┌────────────────────────────────┐            ┌──────────────────────┐      ┌────────────────┐
 │ GPU machines: hsflowd ─┐       │            │ FlowMind API         │      │                │
 │ switches: sFlow ───────┼─UDP──►│ sFlow-RT   │ (one tenant per      │◄─MCP─┤ FlowMind MCP   │◄── GPUProof
 │                        │       │    │       │  owner, Postgres)    │      │ server (token) │    (owner's read key)
 │                        └──────►│ edge forwarder ──HTTPS push──────►│      └────────────────┘
 └────────────────────────────────┘            └──────────────────────┘
```

**Connecting a network, end to end**

1. The owner clicks **Connect network** (My GPUs → Verified agents).
2. GPUProof calls FlowMind's platform API, which creates a tenant just for that owner and returns two keys: an **edge key** (can push and read only this tenant) and a **read key**.
3. GPUProof shows the edge key **once** with copy-paste setup, and keeps the read key **encrypted** (derived from the server secret).
4. The owner runs the edge collector (`deploy/edge` in the FlowMind repo: sFlow-RT + forwarder) on any box at their site, and points `hsflowd` on each GPU machine (or their switch) at it. Only outbound HTTPS leaves the site.
5. The forwarder pushes flow and interface summaries every 30 seconds into the owner's tenant.
6. GPUProof asks FlowMind's MCP server (bearer token + the owner's read key) for top talkers, anomalies and protocol mix for each machine's addresses. One owner's key never sees another owner's data.
7. When the network has seen a machine within 24 hours, its "Network witness" listing check turns green.

**Who sees what**

| | Owner | Renter | Admin |
|---|---|---|---|
| When | Always, own GPUs | Only during their active rental, only traffic after it started | Always |
| Traffic totals and anomalies | Yes | Yes | Yes |
| Addresses the machine talks to | Only when not rented ("renter's peer (hidden)" during rentals) | Yes, their own | Yes |

During rentals, FlowMind anomalies open alerts, and "agent reporting but network sees nothing" raises a warning.

---

## Renter access

`sudo python gpuproof_agent.py serve --server <GPUProof> --public-host <address> --keep-ssh-from <admin CIDR>` on the owner's machine:

1. Checks in every ~20 s with a signed, replay-protected request.
2. For each live rental: creates a separate user with no admin rights (groups `video`, `render`), installs only the renter's **public** key (no agent or X11 forwarding), applies the agreed firewall (nftables), reports the real address and username.
3. When the rental ends **or its end time passes, even if GPUProof is offline**: kills the renter's processes, deletes the account and its files, restores the owner's firewall.
4. The owner's admin network (`--keep-ssh-from`) always keeps SSH access.

The firewall is the effective policy of the owner's security rules (always win) and the renter's rules within the owner's limits. Both can be written in plain English; the AI turns them into rules, code checks conflicts. Tested on real Ubuntu VMs (Multipass) including blocked ports, metadata-service blocking and offline expiry.

---

## Monitoring and alerts

- **Always on, no AI**: every signed batch is checked as it arrives (over the SLA temperature, new ECC errors, critical Xid errors, heat throttling). A 1-minute clock catches machines that went quiet and access agents offline during rentals. FlowMind is polled every 5 minutes for rented machines.
- **AI only when needed**: the model writes a short explanation, SLA impact and next steps when an alert opens or gets worse, never per reading.
- Breaches during a rental open an incident automatically. Alerts resolve themselves when the data is clean again.
- Screens: bell with unread count, **Alerts** page, **Live** tab (owners) and live panel on the rental page (renters).

---

## SLA documents

- Three GPUProof templates (**Starter**, **Production**, **Critical**), each requiring a minimum trust level, plus a clause library (renter data deletion, support response by severity, hardware replacement, network and firewall, hardware protection required, cluster network speed, ending for repeated breaches, acceptable use, custom).
- Opens as a full-screen document: every value is an inline blank you click and type into, like a PDF form; **+ Add clause** inserts sections; **PDF** downloads a real PDF (reportlab).
- **Recommendations come from this GPU's own data**: its peak temperature, throttling, memory errors, PCIe width, past outages, trust level, protection status and rental length.
- **Uptime is measured** from GPUProof's alert records (agent silent, access agent offline, GPU-stopping errors) in the agreed time steps, then the credit table applies. Health breaches add per-breach credits up to the cap.
- Any edit clears both signatures; a signature binds to the SHA-256 of exactly those terms.
- A side panel compares the terms with published SLAs (DigitalOcean GPU Droplets, Voltage Park, AWS EC2, NVIDIA; Vast.ai and Together AI publish none).

---

## How the AI is used

**Muse Ember (`muse-ember-1.0`) is the main model** for every task below (`GPUPROOF_AI=ember`, the default). It is called only when `MODEL_API_KEY` is set and `GPUPROOF_LIVE=1`; otherwise the free offline mock answers, so tests and local work never spend money. `groq` and `openai` exist only for side-by-side comparison. The client paces itself to 55 requests a minute (Ember allows 60 per key).

| Task | When | What code does around it |
|---|---|---|
| Health analysis | Per GPU, on request or new data | Checks every cited value (`dN.field`, `En`, `age_months`, ...) against the data. Drops unsupported claims; lowers the verdict if nothing supports it. Warranty is computed in code. |
| Second opinion | Non-healthy GPUs | Disagreements are shown, not hidden. |
| Network rules | Per party | Strict schema, one retry. Conflicts and fixes are computed in code; the AI only words them. |
| Readiness review | When the facts change | Code runs the checks; the AI summarises. Results are cached by fingerprint. |
| SLA explanation | On check | Breaches and credits are decided in code. |
| Alert explanation | New or worse alerts only | Numbers come from code. |
| Infrastructure advisor | On request | Reads the owner's setup document (treated as data, never instructions) plus measured facts; proposals are validated (shape, own resources only) and applied only when the owner approves. |
| Drop in anything | A seller's screenshot, phone photo, log or PDF | Ember reads images and PDFs natively; a second Ember call acts as a skeptic and tries to disprove each reading; code compares the surviving claims with the signed record. A rejected reading never counts, and a mismatch is flagged only on a reading the skeptic upheld. |

**Budget guard**: before every call, `Budget.reserve()` adds a worst-case cost; if it would pass the limit (`GPUPROOF_BUDGET_USD`, default $8), the call is refused. Spend is saved to disk and every call is traced.

### Cost and accuracy

<!-- ember-numbers:start -->
Full details, per-task breakdown and limits: [docs/EMBER_REPORT.md](docs/EMBER_REPORT.md).

| Measure | Value |
|---|---|
| GPUs scanned by Ember | 2,352 of 2,352 |
| Cost per GPU (incl. second opinions) | $0.00048 |
| Total Ember spend, all features | $1.7922 of $10 (4,873 calls) |
| Exact verdict / within one level | 99.6% / 100.0% |
| Fault recall / false alarms | 100.0% / 0.1% |
| Cited values dropped by code | 42 of 1,638 |
| Unverified evidence shown to users | 0.0% (enforced in code) |
| Network-rule parsing (40 labelled cases) | 100.0% exact |
| Drop in anything, held-out messy documents | 95.1% lies caught, 1.0% honest docs flagged |
<!-- ember-numbers:end -->

---|---|
| GPUs scanned | |
| Total Ember spend | |
| Fault recall | |
| Exact verdict | |
| Within one level | |
| Unverified evidence shown to users | 0% (enforced in code) |

---

## Payments

Stripe, **test mode only** (`sk_test_`/`rk_test_`; live keys are refused in code). Separate charges and transfers: the renter or buyer pays GPUProof through Checkout, payment is confirmed only server-side (session lookup or signed webhook), and owners are paid by transfer to their Stripe connected account (Accounts v2) when a rental ends or a deal completes, minus the platform fee (`GPUPROOF_PLATFORM_FEE_PCT`, default 10%). Unused rental time and disputes are refunded. Without Stripe keys, the app uses its built-in mock flow.

---

## Data sources and credits

- **GPU rental prices**: [GetDeploying](https://getdeploying.com/gpus), GPU rental price history, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Weekly on-demand and spot medians; snapshot in `gpuproof/seed/market_prices.csv`, refresh with `cli fetch-prices`. Demo listings are priced around these real medians.
- **IP ownership**: published IP ranges from AWS, Google Cloud, Oracle and DigitalOcean, and [IPtoASN](https://iptoasn.com) (public domain, PDDL 1.0). Snapshot in `gpuproof/seed/hosting_ranges.csv.gz`, refresh with `cli fetch-ipdata`.
- **SLA comparison**: the published SLA pages listed above, read on 2026-11-28, for comparison only.
- **Attestation roots**: AMD ARK fingerprints (Milan, Genoa, Turin), Intel PCS via `dcap-qvl`, NVIDIA NRAS JWKS. Test vectors and their sources are in `tests/attest_vectors/`.
- **Fault model**: Xid and ECC fields follow public NVIDIA documentation. The demo fleet is synthetic with a fixed seed and a hidden answer key used only for scoring.

---

## Architecture

```
frontend/ (React + TypeScript + Vite) ──build──► web/dist ──served by──► gpuproof/server.py (FastAPI)
                                                                           │
   owner machine: gpuproof/agentkit.py ── signed batches, check-ins ──────►│── store.py (SQLite locally, Postgres/Neon hosted)
   FlowMind MCP (network witness) ◄──── flowmind.py ───────────────────────│── llm.py (mock / Groq / OpenAI / Ember, budget guard)
   Stripe (test) ◄──── payments.py ────────────────────────────────────────│── background: readiness (15 min), monitor (1 min), network (5 min)
```

| Path | What it does |
|---|---|
| `gpuproof/server.py` | API, auth, listings, rentals, deals, pools, SLAs, alerts, owner tools, SPA routes |
| `gpuproof/agentkit.py` | The agent: keygen, collect/push, challenge, capabilities, attest, serve (renter access) |
| `gpuproof/verify.py` | Signature chain, consistency checks, trust levels |
| `gpuproof/attest/` | SEV-SNP, TDX and NVIDIA attestation (L4) |
| `gpuproof/agent.py`, `llm.py`, `mock.py` | Health analysis, evidence check, providers, budget, offline mock |
| `gpuproof/monitor.py` | Alert rules (batch, clock, network) and AI alert explanations |
| `gpuproof/flowmind.py` | MCP client for the network witness; tenant provisioning |
| `gpuproof/ipowner.py` | Local IP-ownership lookup |
| `gpuproof/sla.py`, `sla_doc.py` | SLA terms and checks; templates, clauses, recommendations, PDF |
| `gpuproof/rules.py`, `netpolicy.py`, `nettest*.py` | Network rules, nftables, Docker and real-VM network tests |
| `gpuproof/clusters.py`, `pools.py`, `deals.py`, `readiness.py` | Clusters, multi-owner pools, purchase flow, readiness checks |
| `gpuproof/payments.py`, `prices.py`, `advisor.py`, `ingest/` | Stripe, real prices, AI advisor, log ingesters (nvidia-smi CSV, DCGM, kernel Xid, JSONL, sFlow) |
| `frontend/src/` | Pages and components |
| `scripts/protect.sh` | Level-4 setup guide (dry run by default) |
| `notebooks/gpuproof_colab.ipynb` | Try the agent on a free Colab GPU (test machine only) |

---

## Run it locally

Requirements: Python 3.12+ (3.14 used), Node 22, optionally Docker (FlowMind, network sandbox) and Multipass (real-VM tests).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
(cd frontend && npm install && npm run build)          # builds into web/dist

.venv/bin/python -m gpuproof.cli generate -n 2000       # synthetic demo fleet + clusters
.venv/bin/python -m gpuproof.cli scan --limit 20        # health reports (mock unless an AI provider is set)
.venv/bin/python -m gpuproof.cli seed-users             # demo accounts -> data/demo_accounts.txt
.venv/bin/uvicorn gpuproof.server:app --port 8765       # http://localhost:8765
```

Secrets go in `.env` (git-ignored, `chmod 600`), loaded automatically.

**Tests**: `.venv/bin/python -m pytest -q` (135 tests; the Docker network sandbox and real-VM tests run when Docker/Multipass are available). Postgres path: `GPUPROOF_TEST_PG=<url>`.

**FlowMind locally**: in the FlowMind repo, `docker compose up -d` (pull mode) or `docker compose -f docker-compose.yml -f docker-compose.hosted-sim.yml up -d --build` (hosted mode, push ingest + tokens). Then set `FLOWMIND_API_URL=http://localhost:8080`, `FLOWMIND_PLATFORM_TOKEN`, `FLOWMIND_MCP_URL=http://localhost:8090/mcp`, `FLOWMIND_MCP_TOKEN` in `.env`.

---

## Deploy (free tier)

1. **Neon**: create a project; use its connection string as `DATABASE_URL` for GPUProof. Create a second database `flowmind` in the same project for FlowMind.
2. **FlowMind on Render**: New → Blueprint → the FlowMind repo (`render.yaml`). Set `DATABASE_URL` (the `flowmind` database) on `flowmind-api`, and `TELEMETRY_API_URL` (flowmind-api's public URL) on `flowmind-mcp`. Tokens are generated for you.
3. **GPUProof on Render**: New → Blueprint → this repo (`render.yaml`). Set `DATABASE_URL`, `STRIPE_SECRET_KEY` (test), `STRIPE_PUBLISHABLE_KEY`, `COMPARE_API_KEY` (Groq), and the four FlowMind values: `FLOWMIND_API_URL`, `FLOWMIND_PLATFORM_TOKEN` (= flowmind-api's `PLATFORM_ADMIN_TOKEN`), `FLOWMIND_MCP_URL` (flowmind-mcp URL + `/mcp`), `FLOWMIND_MCP_TOKEN` (= flowmind-mcp's `MCP_AUTH_TOKEN`).
4. **Stripe**: enable Connect (marketplace) in the test dashboard; add a webhook to `<GPUProof URL>/api/stripe/webhook` and set `STRIPE_WEBHOOK_SECRET`; set `GPUPROOF_PUBLIC_URL`.
5. Owners' sites run the FlowMind edge collector; sFlow (UDP) never needs to reach Render.

Free Render services sleep after 15 minutes idle; the first request wakes them (about a minute).

---

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres (Neon) when hosted; SQLite `data/app.db` otherwise (`GPUPROOF_DB` overrides) |
| `GPUPROOF_SERVER_SECRET`, `GPUPROOF_RESULT_SEED` | Signing/encryption secrets (generated on Render) |
| `GPUPROOF_AI` (default `ember`), `MODEL_API_KEY`, `GPUPROOF_LIVE`, `GPUPROOF_RPM`, `GPUPROOF_BUDGET_USD` | Main model (Muse Ember), live switch, pacing, budget guard |
| `COMPARE_API_KEY`, `COMPARE_MODEL`, `OPENAI_API_KEY` | Comparison models only |
| `GPUPROOF_BUDGET_USD` | Hard AI spend limit (default 8) |
| `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`, `GPUPROOF_PUBLIC_URL`, `GPUPROOF_PLATFORM_FEE_PCT` | Payments (test mode only) |
| `FLOWMIND_API_URL`, `FLOWMIND_PLATFORM_TOKEN`, `FLOWMIND_MCP_URL`, `FLOWMIND_MCP_TOKEN` | Network witness |
| `GPUPROOF_TRUST_PROXY` | Read client IPs from `X-Forwarded-For` (set on Render) |
| `GPUPROOF_SCHEDULER`, `GPUPROOF_READINESS_EVERY`, `GPUPROOF_MONITOR_EVERY`, `GPUPROOF_NETWORK_EVERY` | Background loops (0 disables) |

---

## The agent

```bash
python gpuproof_agent.py keygen                                   # machine key; paste the public key into GPUProof
python gpuproof_agent.py collect --push <GPUProof URL>             # signed telemetry, streamed
python gpuproof_agent.py challenge challenge.json                  # level 3
python gpuproof_agent.py capabilities --server <GPUProof URL>      # what protection the machine supports, cloud signals
sudo python gpuproof_agent.py attest attest_challenge.json         # level 4, inside a confidential VM
sudo python gpuproof_agent.py serve --server <URL> --public-host <addr> --keep-ssh-from <cidr>   # renter access
```

The agent needs only outbound HTTPS. Its signing key stays on the machine.

---

## Security and privacy

- Passwords: salted scrypt; sessions: HttpOnly, SameSite=Strict, 12 hours. CSRF header on every write; strict Content-Security-Policy; role and party checks on every endpoint; append-only audit log.
- Agent requests are signed (Ed25519) with timestamp and single-use nonce; batches are hash-chained.
- Renters and owners never share passwords; renters get a temporary unprivileged account removed at the end.
- GPU serials/UUIDs are hashed; telemetry is shown only to the owner, the current renter and admins. Renters lose access when their rental ends; owners don't see renters' network peers during rentals.
- Agent IP addresses are stored and checked locally, never sent to third parties.
- FlowMind keys: one tenant per owner; read keys encrypted at rest; the MCP server requires a bearer token.
- Uploaded documents to the AI advisor are treated as data, not instructions.

---

## Document history and reference library

Every document checked for a GPU becomes a numbered version linked to the one before it. Code compares each new version with the earlier ones: counters that never go down on real hardware (uncorrectable and corrected ECC errors, remapped rows, power-on hours) are flagged if they drop, and a changed model, memory size or serial is flagged as a different card. Ember then explains the changes in plain words. The GPU's owner and admins see every version; anyone else sees the ones they uploaded.

Checks use a reference library (`gpuproof/seed/gpu_reference.json`): NVIDIA's published board specs for each model (memory, maximum power, PCIe link, with source links) and a summary of NVIDIA's Xid error catalog, so a power reading above the card's maximum is caught and each Xid code is shown with its meaning.

**Next, at scale:** once a GPU's evidence (every version, every agent batch, spec sheets, firmware notes, Xid history) outgrows one prompt, retrieval across that library will pick the relevant past versions and references for each new check.

## Known limits

- Below level 4, an owner with admin rights could modify the agent. Ownership statements, IP and machine checks, admin review, payout holds and the network witness make cheating hard and deliberate; only L4 makes it impossible.
- Host sFlow (`hsflowd`) runs on the owner's machine; switch sFlow is the stronger, independent signal.
- `scripts/protect.sh` and the L4 path are tested with real AMD/Intel/NVIDIA data and keys, but not yet on real confidential hardware.
- Small or disguised providers can slip past automatic checks; they reach admin review only if their network name says hosting.
- Free hosting sleeps when idle; the scheduler runs only while the service is awake.
- Health reports are information, not a warranty. Not legal advice.
