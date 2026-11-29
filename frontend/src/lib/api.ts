// Typed client for the GPUProof API. Every write carries the CSRF header.

export type Verdict = "healthy" | "watch" | "risky" | "failing";
export type Role = "owner" | "renter" | "admin";

export interface User { id: number; username: string; role: Role; owner_ref: string | null; created: number }
export interface PriceStats { open: number; last: number; high: number; low: number; change_pct: number }
export interface ListingRow {
  id: string; model: string; region: string; owner: string; age_months: number;
  verdict: Verdict | null; score: number | null; fit_for: string[]; synthetic: boolean;
  second_opinion_disagrees: boolean; price: PriceStats; spark: number[]; level: number | null;
}
export interface Evidence { ref: string; value: number; verified?: boolean }
export interface Issue { category: string; severity: string; claim: string; evidence: Evidence[] }
export interface Report {
  verdict: Verdict; score: number; fit_for: string[]; issues: Issue[]; summary: string;
  sla: { in_warranty?: boolean; warranty_months?: number; violations?: string[] };
  second_opinion: { agree: boolean | null; reason: string; suggested_verdict: Verdict | null } | null;
  evidence_checked: number; evidence_bad: number; downgraded: boolean; model_source?: string;
}
export interface Day { d: number; [k: string]: number | string }
export interface GpuEvent { id: string; day: number; msg: string }
export interface Scope {
  inbound_ports: string; protocols: ("tcp" | "udp" | "icmp")[]; require_specific_source: boolean;
  min_prefix: number; renter_may_change_outbound: boolean;
}
export interface PricePoint { date: string; median: number; min: number; max: number; providers: number; offers: number }
export interface PriceSource { text: string; url: string; license: string; note: string }
export interface MarketRate {
  slug: string; as_of: string; on_demand: PricePoint; spot: PricePoint | null; change_12w_pct: number | null;
  series: PricePoint[]; spot_series: PricePoint[]; source: PriceSource;
}
export interface ListingCheck { key: string; ok: boolean; label: string; detail: string; needed_for: "list" | "rent"; test_machine?: boolean }
export interface GpuDetail {
  id: string; model: string; age_months: number; power_on_hours: number; market: MarketRate | null; listing_checks: ListingCheck[] | null;
  listing: { buy_usd: number; rent_per_hr: number; owner: string; region: string };
  sla_id: string; sla_text: string; days: Day[]; events: GpuEvent[]; report: Report | null;
  synthetic: boolean; not_measured: string[]; collected: { from: string; to: string; samples: number } | null;
  series: { rent: number[]; buy: number[] }; stats: { rent: PriceStats; buy: PriceStats }; renter_scope: Scope;
  verification: Verification | null;
}
export interface Rule {
  id: string; party: string; action: "allow" | "deny"; direction: "inbound" | "outbound";
  protocol: string; ports: string; peer: { type: string; value: string }; source_text: string; note: string;
}
export interface PolicyRule extends Rule { origin: string; text: string }
export interface Conflict {
  rule_a: Rule; rule_b: Rule; kind: string; resolution: string; proposal_text: string;
  explanation: string | null; proposal_plain?: string;
}
export interface Policy { rules: PolicyRule[]; conflicts: Conflict[]; preview: string; note: string; scope: Scope }
export interface Decision { rule: Rule; result: "accepted" | "narrowed" | "refused"; reasons: string[]; applied: Rule | null }
export interface Rental {
  id: string; gpu: string; owner: string; renter: string; hours: number; rate_per_hr: number;
  total_usd: number; created: number; renter_rules: Rule[]; renter_text: string;
  sla: { id: string; status: string } | null; status: string;
}
export interface Clause { key: string; title?: string | null; params: Record<string, string | number> }
export interface Terms {
  template: string; credit_tiers: [number, number][]; downtime_unit_min: number; claim_days: number; replacement_hours: number;
  maintenance_notice_hours: number; maintenance_max_hours_month: number; clauses: Clause[];
  uptime_pct: number; max_temp_c: number; max_thermal_throttle_min_per_day: number;
  max_uncorrectable_ecc_per_week: number; bus_drops_allowed: number; min_pcie_width: number;
  response_hours: number; credit_pct_per_breach: number; max_credit_pct: number; warranty_months: number;
  governing_law: string; dispute_resolution: string; data_use: string; liability_cap: string;
}
export interface Finding { term: string; status: "ok" | "breach"; text: string; evidence: Evidence[]; measured: boolean }
export interface SlaCheck {
  time: number; signed: boolean; note: string;
  result: { findings: Finding[]; breaches: number; credit_pct: number; status: "compliant" | "in_breach" };
  explanation: { summary: string; actions: { owner?: string; renter?: string }; evidence: Evidence[]; source: string };
}
export interface Sla {
  id: string; rental: string; gpu: string; gpu_model: string | null; owner: string; renter: string;
  terms: Terms; terms_hash: string; owner_signed: number | null; renter_signed: number | null;
  status: "draft" | "proposed" | "active"; health: { verdict: Verdict; score: number } | null; last_check: SlaCheck | null;
}
export interface OwnerGpu extends ListingRow { rentals: number; rental_income: number;
  current: { rental: string; renter: string; state: string } | null; busy: string | null; cluster: string | null; listing_checks: ListingCheck[] | null }
export interface Earnings {
  months: number; best: string; note: string;
  series: { lend: number[]; sell_now: number[]; lend_then_sell: number[]; idle: number[] };
  per_month: { income: number; electricity: number; profit: number };
  inputs: Record<string, number | string | null>;
}
export interface Spend { spent_usd: number; limit_usd: number; calls: number; live: boolean }
export interface Meta { report_source: "ember" | "mock"; live_model: boolean; gpus: number; scanned: number; models: string[] }

export class ApiError extends Error { constructor(msg: string, public status: number) { super(msg); } }

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    init.method = "POST";
    init.headers = { "content-type": "application/json", "X-GPUProof": "1" };
    init.body = JSON.stringify(body);
  }
  const r = await fetch(path, init);
  if (r.status === 401 && path !== "/api/me" && !path.startsWith("/api/auth/") && !location.pathname.startsWith("/login")) {
    // session ended (12-hour limit or logged out elsewhere): go to login, then come back here
    location.href = `/login?expired=1&next=${encodeURIComponent(location.pathname + location.search)}`;
  }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = (j as { detail?: unknown }).detail;
    const msg = typeof d === "string" ? d : Array.isArray(d) ? (d[0] as { msg?: string })?.msg ?? r.statusText : r.statusText;
    throw new ApiError(msg, r.status);
  }
  return j as T;
}

export const fmtMoney = (v: number | null | undefined, rent = false) => {
  if (v == null || Number.isNaN(v)) return "–";
  const sign = v < 0 ? "−" : "";
  const a = Math.abs(v);
  return sign + (rent ? `$${a.toFixed(2)}` : `$${Math.round(a).toLocaleString()}`);
};
export const fmtPct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
export const fmtTime = (t: number | null | undefined) => (t ? new Date(t * 1000).toLocaleString() : "–");

// ---------- verification, clusters, rentals, deals ----------
export interface Check { check: string; status: "pass" | "warn" | "fail"; detail: string }
export interface Verification {
  level: number; text: string; agent_id: string; batches: number; chain_ok: boolean; checks: Check[];
  challenge: { ok: boolean; checks: Check[]; tflops: number; device: { name?: string; backend?: string }; time: number } | null;
  first: string; last: string;
}
export interface GpuState { id: string; model: string; verdict: Verdict | null; score: number | null; level: number | null; synthetic: boolean }
export interface ClusterGpuRow { id: string; node: string; verdict: Verdict | null; score: number | null; issues: string[]; status: "available" | "busy" | "sold"; level: number | null }
export interface ClusterFinding { severity: string; text: string; ref?: string; value?: number }
export interface NodeRow { id: string; gpus: number; min_score: number | null; failing: number; usable_for_training: boolean;
  fabric: { node: string; verdict: string; findings: ClusterFinding[] } }
export interface ClusterReport {
  verdict: Verdict; score: number | null; gpus: number; nodes: number; counts: Record<Verdict, number>; unscanned: number;
  weakest_gpu: ClusterGpuRow | null; p10_score: number; fabric_ratio: number; fabric_verdict: string; training_at_scale: boolean;
  usable_gpus: number; usable_nodes: string[]; findings: ClusterFinding[]; node_rows: NodeRow[]; gpu_rows: ClusterGpuRow[]; summary: string;
}
export interface Lot { gpus: number; total: number; per_gpu: number }
export interface ClusterSummary {
  id: string; name: string; model: string; owner: string; region: string; synthetic: boolean; available: number; sold: number;
  rent_per_gpu_hr: number | null; buy_all_available: Lot; listing: { for_rent: boolean; for_sale: boolean };
  verdict: Verdict; score: number | null; gpus: number; nodes: number; counts: Record<Verdict, number>;
  training_at_scale: boolean; usable_gpus: number; fabric: string; fabric_ratio: number;
}
export interface ClusterDetail extends Omit<ClusterSummary, "fabric" | "verdict" | "score" | "gpus" | "nodes" | "counts" | "training_at_scale" | "usable_gpus" | "fabric_ratio"> {
  fabric: { kind: string; expected_busbw_gbps: number; measured_busbw_gbps: number; test: string };
  report: ClusterReport; nodes: { id: string; gpus: string[]; fabric_days: Record<string, number>[] }[];
}
export interface Incident { id: string; opened: number; text: string; acknowledged: number | null; resolved: number | null;
  owner_note: string; response_deadline: number; late: boolean; status: "open" | "acknowledged" | "resolved" }
export interface Probe { direction: string; proto: string; port: number | null; ip: string; expect: string; got: string | null; status: string; decided_by: string; why: string; vantage?: string }
export interface NetTest { mode: "docker" | "vm" | "simulated"; ok: boolean | null; passed: number; total: number; probes: Probe[]; nftables: string; skipped: string[]; seconds?: number; note?: string; time?: number;
  machines?: { host: string; client: string; mac: string } }
export interface RentalFull {
  id: string; gpu: string; gpu_ids: string[]; cluster_id: string | null; owner: string; renter: string; hours: number;
  rate_per_hr: number; total_usd: number; created: number; activated: number | null; ended: number | null; end_reason: string | null;
  state: "awaiting_sla" | "active" | "ended"; usage: { hours_used: number; hours_left: number; cost_so_far: number; ends_at: number | null };
  gpus: GpuState[]; renter_rules: Rule[]; renter_text: string;
  sla: { id: string; status: string; compliance: string | null; credit_pct: number | null } | null;
  access: { ssh: string | null; jupyter: string | null; real: boolean; ssh_keys: { fingerprint: string; comment: string }[]; note: string } | null;
  incidents: Incident[]; network_test: { mode: string; ok: boolean | null; passed: number; total: number; time?: number } | null;
}
export interface DealEvent { time: number; by: string; action: string; note: string; amount?: number }
export interface Deal {
  id: string; kind: "gpu" | "cluster"; gpu_ids: string[]; cluster_id: string | null; seller_ref: string; buyer: string;
  asking: number; offer: number; price: number | null; status: string; created: number; updated: number;
  inspection: { ok: boolean; problems: string[]; snapshot: { hash: string; gpus: Record<string, { verdict: Verdict | null; score: number | null; level: number | null }> }; note: string } | null;
  delivery: { ok: boolean; worse: { gpu: string; before: string; now: string | null; why: string }[] } | null;
  shipping: { note: string; time: number } | null; history: DealEvent[]; you_are: "buyer" | "seller" | "admin"; gpus: GpuState[]; note: string;
}
export interface Agent {
  agent_id: string; label: string; created: number; batches: number; gpu_ids: string[]; level: number;
  verification: Verification | null; challenge: Verification["challenge"]; meta: Record<string, string | number>;
  attestation: { id: string; expires: number; level4: boolean } | null;
  protection: Protection; capabilities: Record<string, unknown> | null;
  platform: { block: string | null; review: string | null };
  network: { provider: string; kind: "cloud" | "datacenter"; asn: string; source: string } | null;
}
export interface Protection { state: "protected" | "capable_not_protected" | "not_capable" | "unknown" | "demo"; label: string; detail: string; guide?: string[]; until?: number }
export interface RenterRow { renter: string; rentals: RentalFull[]; gpus: string[]; income: number; gpu_hours: number; open_incidents: number; late_incidents: number; active: number }

// ---------- readiness, pools, attestation, ledger ----------
export interface ReadinessCheck { area: string; check: string; status: "pass" | "warn" | "fail"; detail: string; fix: string }
export interface ReadinessReport {
  target: string; intent: string; verdict: "ready" | "ready_with_warnings" | "not_ready"; checks: ReadinessCheck[];
  analysis: { summary: string; actions: string[]; source: string }; trigger: string; time: number; allocation?: string | null; gpus: number;
}
export interface PoolMember { owner: string; gpus: number; signed: boolean; signed_at: number | null; healthy: number; min_level: number | null }
export interface PoolUnit { kind: "cluster" | "fleet"; model: string; gpus: number; nodes: number; owners: string[]; fabric: string | null; avg_score: number; rate_per_hr: number }
export interface PoolTerms { split: string; manager_fee_pct: number; exit_notice_days: number; min_level_to_join: number; breach_policy: string; sale_rule: string; governing_law: string; dispute_resolution: string }
export interface Pool {
  id: string; name: string; manager: string; status: "forming" | "active"; terms: PoolTerms; terms_hash: string;
  listing: { for_rent: boolean; for_sale: boolean }; kind: "cluster" | "fleet"; gpus: number; free: number; members: PoolMember[];
  models: string[]; sites: string[]; fabrics: string[]; units: PoolUnit[]; rate_per_gpu_hr: number | null;
  gpu_ids: string[] | null; you_are_member: boolean; you_signed: number | null;
}
export interface AttestCheck { group: string; check: string; status: "pass" | "fail"; detail: string }
export interface AttestResult {
  id: string; agent_id: string; level4: boolean; issued: number; expires: number; nonce: string; summary: string;
  cpu: { provider?: string; vendor?: string; product?: string; measurement?: string | null; tcb_status?: string };
  gpu: { gpus?: { name: string; ueid: string; hwmodel: string; driver: string; vbios: string }[] }; checks: AttestCheck[]; signature: string;
}
export interface LedgerEntry { time: number; ref: string; amount: number; kind: string; note: string }
export interface PlanUnit { kind: "cluster" | "fleet"; model: string; gpus: number; nodes: number; fabric: string | null; sites: string[]; avg_score: number; rate_per_hr: number; price: number; gpu_ids: string[] }
