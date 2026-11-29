# GPUProof: system flows, data and security

How every kind of user moves through GPUProof (screens), what happens underneath (endpoints, checks, data written), where each piece of data lives and who can see it, how clusters and pools work, and how the system is secured. Everything here matches the code as of 2026-11-28.

Plain-English conventions: **owner** = someone who lends or sells GPUs; **renter** = rents GPU time; **buyer** = buys hardware; **agent** = the GPUProof program on the owner's machine; **FlowMind** = the network witness (sFlow); **test mode** = Stripe test keys only, no real money.

---

## 1. The system at a glance

```
                     ┌───────────────────────── GPUProof server (FastAPI) ──────────────────────────┐
 Browser (React) ───►│ auth · listings · rentals · deals · pools · SLAs · alerts · owner tools · admin│
                     │ background: monitor (1 min) · network (5 min) · readiness (15 min)            │
                     └───┬──────────────┬───────────────┬──────────────┬──────────────┬─────────────┘
                         │              │               │              │              │
                   Postgres/SQLite   AI provider     Stripe (test)   FlowMind MCP   seed data
                   (all records)     (mock/Groq/     Checkout,       (sFlow witness, (prices, IP
                                     OpenAI/Ember)   transfers       per-owner key)  ownership)
                         ▲
 Owner's machine ────────┘ agent: signed telemetry push · check-ins (serve) · capabilities · challenge · attestation
 Owner's site ──► FlowMind edge collector (sFlow-RT + forwarder) ──HTTPS──► FlowMind API ◄── FlowMind MCP
```

**Actors**: visitor, renter, buyer, owner, pool manager and pool members, admin, the agent (a machine identity), FlowMind, Stripe, the AI model.

**Background jobs** (all can be turned off with `GPUPROOF_SCHEDULER=0`):

| Job | Every | Does |
|---|---|---|
| Monitor clock | 60 s | Agent silent (warn after 15 min; serious after 60 min during a rental), access agent offline during a rental (> 5 min) |
| Network witness | 300 s | Asks FlowMind about rented machines and machines that want to be listed; opens/resolves network alerts; refreshes "seen on the network" |
| Readiness | 15 min | Re-runs readiness checks on live rentals and open deals; AI summary only if the facts changed |
| Per batch (event) | on push | Consistency checks, trust level, batch alert rules, report goes stale |

---

## 2. Data inventory: what is stored, where, who sees it

| Data | Stored in | Who can see it | Notes |
|---|---|---|---|
| Accounts (username, role, owner reference) | `users` | The user; admins | Password: scrypt (n=2^14, r=8, p=1), 16-byte random salt; never stored or logged in plain text |
| Sessions | `sessions` | Nobody (only SHA-256 of the token is stored) | 32-byte random token in an HttpOnly, SameSite=Strict, Secure (on HTTPS) cookie; 12 h |
| Agent identity | `agents` (public key, label, metadata, chain head, capabilities, last IP, IP check, last seen, network seen) | Owner; admins | The private key never leaves the machine |
| Telemetry batches | `docs` kind `batch` | Owner; current renter (live view, own rental window only); admins | Signed, hash-chained, raw text kept for audit |
| GPU records (daily aggregates, events) | `docs` kind `real_gpu` | Public summary on listings (health, level); full table to owner/renter/admin | GPU serials and UUIDs are hashed (`real-<8 hex>`) |
| Health reports | `docs` kind `report` | Public (on listings) | Every cited number re-checked; model name recorded |
| Rentals | `rentals` | Renter, owner, admin | Includes SSH public keys (fingerprints shown), renter rules, access record, paid flag |
| SLAs | `slas` | Both parties, admin | Terms JSON + SHA-256; signatures are timestamps bound to that hash; last check |
| Network policies and rule history | `gpu_policy`, `rule_changes` | Owner; renter of that GPU (effective policy); security details redacted for strangers | |
| Deals (purchases) | `deals`, `ownership` | Buyer, seller(s), admin | Inspection snapshot hash, delivery check, ledger |
| Pools | `pools`, `pool_members` | Members; public listing summary | Terms + per-member signatures |
| Money | `payments`, `payouts`, `ledger` | Parties, admin | Stripe ids only; no card or bank data ever touches GPUProof |
| Alerts | `alerts` | Owner (all on own GPUs), renter (only those raised during their rentals), admin | AI explanation stored with model name |
| Incidents | `incidents` | Renter, owner, admin | Auto-opened on SLA breaches during a rental |
| Readiness results | `readiness` | Parties; security findings redacted for non-parties | Cached by fingerprint |
| Advisor sessions | `docs` kinds `advisor`, `advisor_applied` | Owner | The uploaded document is stored with the session |
| FlowMind read key | `kv` (`flowmind:<owner>`) | Nobody in plain text | Fernet-encrypted with a key derived from the server secret |
| Agent nonces | `agent_nonces` | Server only | Kept 10 minutes for replay protection |
| Audit log | `audit` | Admins | Append-only: logins, failed logins, rule changes, signatures, payments, ownership statements, alerts, AI runs |
| Real market prices | `gpuproof/seed/market_prices.csv` | Public | GetDeploying, CC BY 4.0 |
| IP ownership table | `gpuproof/seed/hosting_ranges.csv.gz` | Server only | Cloud ranges + IPtoASN (public domain) |
| AI traces and spend | `traces/` | Admins (spend meter) | Prompt, response, tokens, cost per call |

FlowMind (separate service, separate database): per-owner tenant with flow summaries per minute, interface utilisation per minute, anomalies, baselines, API keys (SHA-256 hashes), MCP call audit.

---

## 3. Flows by user

Each flow lists **UI/UX** (what the person sees and does) then **Technical** (endpoints, checks, data).

### 3.1 Visitor (not logged in)

**UI/UX**
- `/` shows the landing page: headline, example health report, this week's real cloud rates (GetDeploying), how renting and listing work, trust levels L1–L4, call to action. Shared GPU links (`/?gpu=…`) open the market directly.
- Can browse **Market**, **Clusters**, **Pools**, **Reports** and GPU detail drawers (health report, trust level, real market rate, simulated price chart, SLA summary). Rent/buy buttons ask to log in.
- Footer: Terms & privacy, data credits. Unknown pages show "Page not found". A test-mode line sits on every page.

**Technical**
- Public reads: `GET /api/meta`, `/api/listings` (default `scope=verified`; `scope=demo` for synthetic), `/api/gpus/{id}`, `/api/clusters`, `/api/pools`, `/api/reports`, `/api/market/prices`, `/api/sla/library`, `/api/agent/download`.
- Unknown non-API paths return the app shell with **status 404**; API errors stay JSON.

### 3.2 Sign up and log in (everyone)

**UI/UX**
- `/login`: log in or create an account; choose "Rent or buy GPUs" or "Lend my GPUs" (deep links: `/login?mode=signup&role=owner`). Terms must be accepted. Owners land on **My GPUs**, others on their requested page.
- Session lasts 12 hours; when it expires, any action sends you to `/login?expired=1` with a notice and returns you afterwards.

**Technical**
- `POST /api/auth/signup` (username 3–32 chars, password 10–200 chars, role renter/owner, terms) → `users`; owners get an `owner_ref`.
- `POST /api/auth/login` → limiter: 5 failures per username + client IP per 15 min (client IP from `X-Forwarded-For` behind Render) → `sessions` row with the token's SHA-256 → cookie. Failures are audited.
- Every request: `GET /api/me` resolves the session; `need(role)` / `need_owner` guard endpoints; every write needs the `X-GPUProof: 1` header (CSRF).

### 3.3 Owner

#### a) Enrol a machine and get it verified

**UI/UX** (My GPUs → Verified agents)
1. "How listing works" card: download the agent (one Python file), `keygen`, paste the public key, fill in label, age, hours used, SLA tier, price to buy and rent, region, site and fabric (for clusters).
2. Run `collect --push <server>` on the machine. Within minutes the agent card shows batches, the trust level (L1 → L2), consistency checks, and the GPU appears under **Fleet**.
3. Optional L3: **Get challenge** → run `challenge challenge.json` on the GPU → upload the result → "Challenge passed".
4. Optional L4: **Hardware protection** panel shows *Protected / Capable, not protected / Not capable / Unknown*, with a 5-step guide and `scripts/protect.sh`.
5. **Can this machine be rented or sold?** pick *I own it*, *I lease this physical hardware and the contract allows it*, or *Test machine only*, and tick the confirmation. Cloud and notebook machines are locked to *Test machine only*; data-centre and tunnelled machines show "an admin will check".

**Technical**
- `POST /api/owner/agents` stores the public key and metadata, returns `agent_id`.
- `POST /api/agents/{aid}/push` (no login: the signature is the authentication) → `verify_chain`: each batch's Ed25519 signature over its canonical JSON, `payload_sha256`, `seq` = last + 1, `prev` = hash of the last accepted batch, `live` flag, creation time. Any failure rejects the whole push (409) and is audited. Accepted batches → `docs`; chain head → `agents`.
- `_rebuild_agent_gpus` parses all batches (nvidia-smi CSV and other formats), builds daily aggregates and events, runs **consistency checks**: has samples · counters only go up (ECC, remapped rows, PCIe replays) · values in physical range (temp 0–110 C, util 0–100%, power 0–1500 W) · signal looks natural (temperature and power not both flat) · physics agree (power vs utilisation vs power limit) · timing is consistent (in order, steady cadence, UTC offset). Level: L0 unsigned, L1 signed + live, L2 all checks pass, L3 + challenge within 30 days, L4 + attestation (24 h).
- Challenge: `POST /api/owner/agents/{aid}/challenge` → HMAC-signed nonce (valid 1 h) → the agent multiplies two integer matrices derived from the nonce, returns a digest + timing, signed. Server recomputes the digest and checks: correct answer, ran on CUDA, device name matches the listing, speed between 25% and 120% of that GPU's FP32 peak.
- Capabilities: `POST /api/agents/{aid}/capabilities` (signed) → CPU SEV-SNP/TDX, inside a confidential VM, GPU confidential-computing capable/on, hosted-notebook and cloud detection, host signals (metadata service, cloud-init datasource, NIC vendors, default route through a tunnel, BMC, hypervisor flag).
- Attestation: `POST /api/agents/{aid}/attest/challenge` → nonce; agent builds a bundle inside the CVM (configfs-tsm report binding nonce + agent key + GPU evidence via SHA-512 `report_data`); `POST /api/agents/{aid}/attest` → AMD chain to pinned ARK roots (Milan/Genoa/Turin) or Intel TDX via `dcap-qvl` with Intel PCS; NVIDIA evidence via NRAS JWT checked against its JWKS and certificate chain; measurement must be on the admin's approved list; nonce single-use; result signed with the server's Ed25519 key, valid 24 h; public key at `/api/attestation/public-key`. Inside a CVM the agent re-attests every 12 h by itself.
- Ownership: `POST /api/owner/agents/{aid}/ownership` → refused (409) if `_platform_flags` finds a cloud/notebook; data-centre network or tunnel → `review: pending` for admins. Logged in `audit`.
- IP checks: middleware records the client IP of every successful agent request; looked up locally in the cloud/ASN table; also the renter-facing `public_host` is resolved and checked.

#### b) Health check and reports

**UI/UX**: GPU panel → **Health** tab → *Run health check*; report with battery, verdict, "good for", issues each with evidence values; second opinion if not healthy. **Reports** page: all GPUs, filters, CSV/JSON export, *Analyze what needs it* (background job with progress).

**Technical**: `POST /api/owner/gpus/{gid}/check` or `POST /api/owner/analyze-all` → job (`GET /api/owner/jobs/{jid}`). The model returns JSON; `verify_evidence` resolves every reference (`d3.temp_max`, `E7`, `age_months`, …) against the record; mismatches beyond 0.51 or 1% are removed; a bad verdict with no supported issue is lowered to *watch*; warranty is computed in code. Provider errors and rate limits fail fast (no long sleeps); budget guard refuses calls past the limit. New telemetry marks the report stale.

#### c) Connect the network (FlowMind)

**UI/UX**: Verified agents → **Network witness (FlowMind)** card → *Connect network* → edge key shown once with copy buttons, setup commands for the edge collector and `hsflowd`, and a table of machines with "seen on the network" times. *Issue a new one* re-keys.

**Technical**: `POST /api/owner/network/connect` → FlowMind `POST /platform/tenants` (platform token) → tenant + edge key (operator) + reader key (viewer). Reader key Fernet-encrypted into `kv`. Witness calls go to the MCP server with `Authorization: Bearer <MCP token>` and `X-FlowMind-Key: <owner's reader key>`; tools used: `get_top_talkers`, `get_recent_anomalies`, `summarize_protocol_mix` (read-only allowlist). When the machine's addresses appear, `agents.network_seen` is set; listing requires it within 24 h when FlowMind is configured.

#### d) Network security and renter limits

**UI/UX**: GPU panel → **Network security**: write owner rules in plain English ("Block outbound 169.254.169.254. Block inbound 3389.") and set renter limits (which ports renters may open, protocols, must name a source, smallest network size, may change outbound). Rule history shows every change.

**Technical**: `POST /api/owner/gpus/{gid}/policy` → AI parses text into structured rules (strict schema, one retry) → stored with version; `Scope` validated by code (no AI). Effective policy = owner rules first (always win) + renter rules inside the scope; conflicts and the narrower fix are computed in code. `compile_nft` turns the policy into an nftables ruleset (`table inet gpuproof`), applied by the agent.

#### e) Listing checklist, pricing and going live

**UI/UX**: each GPU shows *Listed for rent and sale*, *Listed for sale; not yet rentable*, *Not listed yet* (with each step and how to fix it), or *Test machine · not listed*. Fleet list shows *listed / not listed / test machine* badges.

**Technical**: `listing_checks`: ownership · agent · signed (L1) · consistent (L2) · fresh (≤ 7 days) · report not failing · price and SLA · network witness (≤ 24 h, when configured) · access agent (≤ 15 min; needed to rent). Market default (`scope=verified`) shows only GPUs passing all list checks; rent/offer endpoints call `_require_listed` and refuse with the first missing step.

#### f) Give renters access (`serve`)

**UI/UX**: instructions on Verified agents; the rental page then shows the renter "live on the owner's machine" and the SSH command.

**Technical**: see [Renter access](#34-renter) (technical) and section 5.

#### g) Clusters, pools, earnings

**UI/UX**: **Clusters** tab (create a cluster from GPUs on one fabric), **Auto-plan** (how the fleet splits into sellable units), **Renters** (per renter: rentals, GPU hours, income, incidents), **Earnings ledger**, payout onboarding (Stripe Connect), **AI advisor** page.

**Technical**: see section 4 for clusters and pools; `GET /api/owner/plan`, `/api/owner/renters`, `/api/owner/ledger`, `/api/owner/earnings` (break-even and profit model using real power draw when available), `GET/POST /api/owner/payouts[/onboard]` (Stripe Accounts v2 recipient, hosted onboarding).

#### h) AI advisor

**UI/UX**: paste or upload a description of the setup → problems with evidence, follow-up questions (answer to refine), proposed changes (security rules, renter limits, site/fabric, new cluster, advice). Each can be edited, then approved; nothing changes otherwise.

**Technical**: `POST /api/owner/advisor` → facts (machines, GPUs, policies, findings) + document marked as untrusted data → model JSON → `validate` drops unknown action types and anything touching GPUs/machines the owner does not own → `POST …/apply` re-validates the (possibly edited) action, refuses type changes, executes it through the normal code paths, audits it.

#### i) Live view and alerts

**UI/UX**: GPU panel → **Live**: last data / access agent times, current temp/power/utilisation, temperature chart with the SLA limit line, power and utilisation chart, network panel (FlowMind), open alerts. Bell in the top bar; **Alerts** page with severity, evidence, AI explanation, SLA impact, *Acknowledge*.

**Technical**: `GET /api/gpus/{gid}/live` (newest 6 batches, max 240 points), `GET /api/gpus/{gid}/network`, `GET /api/alerts`, `POST /api/alerts/{id}/ack`. Rules in `monitor.py` (section 1).

### 3.4 Renter

#### a) Find a GPU or cluster

**UI/UX**: **Market**: real cloud rate cards (on-demand and spot medians, 12-week change, "here vs market"), filters (health, use, model), *Verified GPUs* vs *Demo listings*, rent $/hr or buy $ toggle, sortable table with battery, trust level, 30-day price. Drawer: health report, real market rate chart with this listing's price line, verification checks, SLA, telemetry table. **Clusters**: cards with usable-for-training count, fabric speed, failing GPUs, price.

**Technical**: `GET /api/listings`, `/api/gpus/{id}` (includes `market`, `listing_checks`, `protection`), `/api/clusters/{id}`.

#### b) Rent

**UI/UX**: choose hours → *Rent this GPU* (or a count from a cluster/pool) → rental page in **Awaiting SLA**: steps, readiness panel, SLA preview card.

**Technical**: `POST /api/gpus/{gid}/rent` (or `/clusters/{cid}/rent`, `/pools/{pid}/rent`) → `_require_listed(gid, "rent")` → `_create_rental`: one owner per rental (except signed pools), GPUs not busy (lock), rate = sum of current rates → `rentals` (status `awaiting_sla`) + SLA draft from the GPU's data (template Starter or Production) → automatic readiness run.

#### c) Readiness check (manual + automatic)

**UI/UX**: readiness panel with pass/warn/fail per area (security, network, availability, ownership, health, trust, placement, SLA) and an AI summary; *Run again*.

**Technical**: `POST /api/readiness`, `GET /api/readiness/{kind}/{ref}`; `run_checks` (code) covers: nothing sensitive open to the internet (SSH, RDP, Jupyter, VNC, Redis, Docker API, admin UI) · cloud metadata blocked · renter limits tight · renter can reach the machine · GPUs free · single owner or signed pool · no failing/risky GPUs · every GPU reported · second opinion agrees · telemetry fits the SLA · verified level 2+ · level 4 (when required) · protection turned on where possible · attestation stays valid · one shared fabric for training · fabric bandwidth · links stable · SLA signed and met · owner rules set · renter rules accepted · conflicts resolved · rules proven in the sandbox. AI summary only when the fingerprint of the facts changes; auto-run on rental created, rules changed, SLA signed, network test, deal moves, and every 15 minutes.

#### d) Agree the SLA

**UI/UX**: SLA page → preview card (mini page, key terms, number of suggestions) → **Open and edit**: full-screen document; click any blue blank to type; grey values come from the rental; template switch (Starter/Production/Critical); *+ Add clause*; credit table editor; suggestions panel ("This GPU reached 74.9 C… Tighten to 80 C"); comparison with published SLAs; *Save*, *PDF*. Then tick the agreement box and *Sign as renter*.

**Technical**: `GET /api/sla/library` (templates, clauses, section templates), `GET /api/slas/{id}/document` (sections, recommendations, comparison), `POST /api/slas/{id}/terms` (Pydantic-validated; clause keys must exist; params ≤ 600 chars; saving clears both signatures), `POST /api/slas/{id}/sign` (must send the current `terms_hash`; owner and renter sign separately; both → `active`), `GET /api/slas/{id}/pdf` (reportlab). Activation happens when the SLA is active **and** (paid, or Stripe off).

#### e) Pay (test mode)

**UI/UX**: *Pay* → Stripe Checkout (test card) → back to the rental, confirmed.

**Technical**: `POST /api/rentals/{rid}/pay` → Checkout Session (metadata kind/ref, `transfer_group`) → `POST /api/payments/confirm` or signed `POST /api/stripe/webhook` → `_settle` (idempotent; looks the session up server-side; never trusts the browser) → `paid` → `_maybe_activate`.

#### f) Get access and use the machine

**UI/UX**: **Your access** card: add SSH public key (fingerprint shown); badge *waiting for the machine* → *live on the owner's machine*; `ssh r1a2b3c@<host>` with copy button; note "use the private key that matches; no admin rights; removed at the end". Network rules panel (write in plain English, see accepted/rejected with reasons), **Test my rules** (real VMs or containers), live readings and alerts, network panel, incidents, extend, end.

**Technical**
- `POST /api/rentals/{rid}/ssh-keys` (validated OpenSSH public key; fingerprints stored).
- Agent `serve` loop: signed `POST /api/agents/{aid}/assignments` (timestamp ±120 s, single-use nonce, enrolled key) → for each rental of its GPUs: user `r<rental id>`, the renter's keys (prefixed `no-agent-forwarding,no-X11-forwarding`), groups `video,render`, nftables from the effective policy with the owner's admin CIDR kept → signed `POST …/assignments/{rid}/status` (`provisioned` with host/port, or `error`) → rental shows the real SSH command (only to the renter and admins).
- `POST /api/rentals/{rid}/rules` → parsed, checked against scope and owner rules → accepted/rejected with reasons; `GET …/policy`, `…/nftables`, `…/changes`.
- `POST /api/rentals/{rid}/network-test?where=auto|vm|docker` → probes generated from the policy run against a real ruleset (Multipass VMs or Docker sandbox), pass/fail per probe.
- `POST /api/rentals/{rid}/incidents`, `POST /api/incidents/{iid}` (owner acknowledges/resolves).
- `GET /api/gpus/{gid}/live` and `/network`: renter only while the rental is active, only data after it started.

#### g) End, refunds, credits

**UI/UX**: *End rental* (either side) or time runs out → access disappears; SLA check shows compliant or breaches and the credit owed.

**Technical**: `POST /api/rentals/{rid}/end` → status `ended` → agent revokes on next check-in (or locally when `ends_at` passes, even if GPUProof is unreachable): kill processes, delete user and home, restore the owner's baseline firewall → unused time refunded through Stripe → owner payout transfer (minus platform fee) → `POST /api/slas/{id}/check`: measured uptime from serious/critical alert intervals during the rental, rounded up to the agreed steps, credit from the tier table + per health breach, capped.

### 3.5 Buyer (purchasing hardware)

**UI/UX**: *Buy $* mode → *Send offer* → deal page with a step bar: offer → (counter) → accepted → inspection snapshot (health, level per GPU, hash) → fund escrow (Stripe test) → seller ships → delivery check → accept or dispute → completed/refunded. Buyer can buy a single GPU, a cluster (all, healthy only, or a count) or from a pool.

**Technical**: `POST /api/deals` → `deals`; `POST /api/deals/{did}/act` follows the transition table (who may do what): seller accept/counter/decline · buyer accept_counter/decline/counter · buyer fund_escrow (after inspection; Stripe required when enabled: `POST /api/deals/{did}/pay`) · seller ship · buyer accept_delivery/dispute · admin release/refund. Inspection freezes a snapshot (verdict, score, level per GPU, cluster fabric) and its hash. Delivery check: the agent on the delivered machine must report the same GPUs with no worse state. Completion: payouts split across sellers (multi-seller and pool deals), `ownership` transferred (the buyer becomes an owner and gets owner tools), ledger entries.

### 3.6 Pool manager and members (several owners, one offer)

**UI/UX**: **Pools** → *Start a pool* (terms: revenue split by each GPU's rate, manager fee 0–20%, exit notice 0–180 days, minimum trust level to join, who pays SLA credits (the member whose GPU caused the breach), sale rule (every member in a sale must accept the price), governing law, disputes) → other owners join → each member contributes GPUs and signs the terms → pool becomes active and is listed; renters rent by count.

**Technical**: `POST /api/pools`, `/{pid}/terms`, `/{pid}/contribute`, `/{pid}/sign` (bound to `pool_hash`: the terms **and** which member contributes which GPUs; any change clears every signature), `/{pid}/rent` → `allocate` picks GPUs (best-fit by model, fabric if needed for training, minimum level and score, never busy ones) → the manager signs the SLA for the pool as the pool agreement allows → revenue `split_revenue`: each GPU earns by its own rate, the manager fee off the top, rounded to cents with the remainder to the largest share so it always sums exactly.

### 3.7 Admin

**UI/UX**: **Audit & spend**: totals, AI spend vs budget, audit log (latest 200), approved attestation measurements, **Ownership to check** queue (statement, why it was flagged, both addresses and their networks; approve or reject with a note the owner sees), dispute decisions on deals.

**Technical**: `GET /api/admin/overview`, `/audit`, `GET/POST /api/admin/measurements`, `GET/POST /api/admin/ownership-reviews[/{aid}]`, deal `release`/`refund`. Admin sees every alert and full network detail.

### 3.8 The agent (machine identity)

| Command | Talks to | Proof |
|---|---|---|
| `keygen` | nothing | Ed25519 key in `~/.gpuproof` (or `/root/.gpuproof`), mode 600 |
| `collect --push` | `/api/agents/{aid}/push` | Signed, chained batches; supported nvidia-smi fields probed per driver |
| `challenge` | file upload | Signed result of the nonce-derived matrix multiply |
| `capabilities --server` | `/capabilities` | Signed request |
| `attest` | `/attest/challenge`, `/attest` | CPU + GPU hardware evidence bound to nonce and key |
| `serve` | `/assignments`, `/assignments/{rid}/status`, `/capabilities` (6 h), auto-attest (12 h) | Signed requests; local state of active rentals for offline expiry |

Only outbound HTTPS. No inbound ports for the agent itself.

---

## 4. Clusters and pools in depth

**What a cluster is**: GPUs on several nodes that share one high-speed fabric (InfiniBand or RoCE), so one training job can span them. A cluster is only as good as its weakest card and link.

**How a cluster is checked** (`cluster_report`): per-GPU health and level · usable-for-training count (healthy, not busy) · p10 health score and weakest GPU · fabric ratio = measured all-reduce bus bandwidth / expected for that fabric → healthy at ≥ 85%, watch at 70–85%, risky below 70% · link stability · failing GPUs listed. Cluster listing shows these plus price per GPU-hour and total.

**Renting a cluster**: by count; `pick_gpus` never takes failing, unreported or busy GPUs, prefers whole usable nodes, then the healthiest cards. Readiness adds placement checks: one shared fabric, bandwidth, stable links. SLAs for multi-node rentals can add the *Cluster network speed* clause (minimum % of expected bandwidth, a breach per day below it). FlowMind's `detect_fabric_imbalance` and `get_rdma_health` tools exist for switch-level fabric data.

**Creating clusters**: owners group their GPUs by site and fabric (`POST /api/owner/clusters`); the agent's enrolment carries `site` and `fabric`; the AI advisor can propose placements and clusters from a datasheet; **Auto-plan** (`plan_units`) splits a fleet into training clusters per fabric (whole clean nodes) and fleets for the rest.

**At scale (10,000 GPUs or several companies)**: placement is site → fabric → node; allocation is best-fit by model, fabric, level and score; pools let several owners sell as one with signed terms, exact cent-level revenue splits and exit notice; every GPU keeps its own agent, chain and trust level, so one bad member cannot hide behind the pool.

---

## 5. Security: how each layer is protected

### 5.1 Layers

| Layer | Protection |
|---|---|
| Accounts | scrypt passwords (10–200 chars), hashed session tokens, HttpOnly + SameSite=Strict + Secure cookie, 12 h expiry, 5 failed logins per user+IP per 15 min |
| Web | CSRF header on every write; Content-Security-Policy `default-src 'self'`, no inline scripts, `frame-ancestors 'none'`, `object-src 'none'`; `X-Frame-Options: DENY`, `nosniff`, `no-referrer`; 6 MB request limit; safe redirect check after login |
| Authorisation | Role checks on every endpoint; party checks (renter/owner/seller/member) on every object; strangers get 404/403; renters lose access when their rental ends; owners don't see renters' network peers; security findings redacted for non-parties |
| Agent identity | Ed25519 per machine; signed requests with ±120 s timestamp and single-use nonces (stored 10 min); telemetry batches hash-chained with sequence numbers; whole push rejected on any mismatch |
| Data integrity | Consistency checks; challenge with server-recomputed answer; L4 hardware attestation with pinned roots, approved measurements, single-use nonces, signed results that anyone can verify offline |
| AI | Every cited number re-checked by code; breaches, credits, conflicts, readiness decided by code; AI only explains; strict JSON schemas with retries; uploaded documents treated as data; advisor actions validated and owner-approved; budget guard; Ember only when explicitly live; per-call traces |
| Ownership and fraud | Logged ownership statement; cloud/notebook detection on the machine (hardware IDs, metadata service, cloud-init, cloud NICs, tunnels); local IP-ownership lookup of agent and renter-facing addresses; admin review for data-centre and tunnelled machines; listings require every check |
| Renter isolation on the owner's machine | Separate unprivileged user per rental, only the renter's public key, no agent/X11 forwarding, nftables policy (owner rules always win; cloud metadata blocked by default; renter can only open what the owner allows, from named sources), owner admin SSH always kept, processes killed and account deleted at the end, enforced even when GPUProof is offline |
| Network witness | FlowMind tenant per owner; edge key can only push and read its own tenant; GPUProof's read key encrypted at rest; MCP bearer token; read-only tool allowlist; seeded dev key disabled on hosted servers |
| Payments | Test keys only (live refused in code); Stripe-hosted Checkout and onboarding (no card or bank data in GPUProof); settlement verified server-side or by signed webhook; idempotent settle; escrow-style hold until rental end or delivery accepted; refunds for unused time and disputes |
| Secrets | `.env` git-ignored and mode 600; on Render, generated or entered in the dashboard; server secret derives HMAC and encryption keys; attestation result key from a seed or PEM |
| Privacy | GPU serials hashed; IP checks local; no trackers or ads; robots.txt keeps private pages out of search engines; audit log for accountability |
| Availability | AI rate limits fail fast; FlowMind and AI outages degrade to "unavailable" without blocking core flows; agents enforce rental ends locally |

### 5.2 Threats and how they are handled

| Threat | Mitigation | What remains |
|---|---|---|
| Owner edits or fabricates telemetry | Signatures + chain + consistency checks + challenge; L4 makes the agent tamper-proof | Below L4, a root owner could modify the agent; network witness, challenges, admin review and payout holds raise the cost |
| Owner lists a cloud server or Colab | Machine signals, IP ownership, admin review, test-machine lock | Disguised small providers that don't say "hosting" |
| Owner hides a cloud behind a VPN | Tunnel default-route detection; renter-facing address checked; tunnel providers flagged | An owner who modifies the agent and runs a clean-looking relay |
| AI invents a problem or hides one | Evidence check removes unsupported claims; second opinion; verdict lowered if nothing supports it | Model can miss a real fault the data shows weakly |
| Prompt injection in uploaded docs or rule text | Documents marked untrusted; outputs validated against schemas and ownership; owner approval | None known for the defined actions |
| Renter attacks the owner's network or cloud metadata | Owner rules first; metadata blocked by default; scope limits; nftables applied on the machine; network tests | Owner's own misconfiguration if they loosen limits |
| Owner snoops on renter | Separate account, no shared passwords; SLA clause on traffic content; owner sees totals, not renter peers | An owner with root can still inspect the machine; L4 (confidential VM) is the real fix for sensitive work |
| Past renter keeps access | Accounts removed at end; offline expiry; API access to live/network data ends with the rental | None known |
| Replay or forged agent requests | Timestamp window, nonces, signatures, chain | Compromised agent key on an owner's machine (owner can re-enrol) |
| Cross-owner data leaks in FlowMind | Tenant per owner; keys scoped; tested isolation | Platform tokens must be kept secret |
| Payment fraud | Stripe-hosted, server-side verification, signed webhooks, test mode | Live mode is not enabled in this build |
| Account takeover | Strong hashing, rate limiting, HttpOnly cookies, CSP | No 2FA yet |

---

## 6. When something fails

| Failure | What happens |
|---|---|
| GPUProof offline | Agents keep collecting; `serve` keeps enforcing rental end times and removes access on time; pushes resume with the chain intact |
| Agent offline | "No data" alert after 15 min (serious after 60 min during a rental, counted as downtime) |
| Access agent offline during a rental | Serious alert after 5 min |
| FlowMind down | Network panel shows the error; network alerts are not resolved by mistake; listing check keeps its last "seen" for 24 h |
| AI provider down or rate-limited | Health checks return 503 quickly; alerts and SLA decisions still work (code); explanations show "unavailable" |
| Stripe down | Payment step fails visibly; nothing activates without confirmed payment |
| Render free tier asleep | First request wakes it (~1 min); background loops pause while asleep |

---

## 7. Known gaps

- No two-factor login yet.
- L4 is implemented and tested with real vendor data but not yet on real confidential hardware.
- Host sFlow comes from the owner's machine; switch sFlow is the independent signal.
- Live payments are deliberately disabled.
- Demo listings are synthetic; only verified listings come from real machines.
