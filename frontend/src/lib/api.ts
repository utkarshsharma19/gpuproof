// Typed client for the GPUProof API. Every write carries the CSRF header.

export type Verdict = "healthy" | "watch" | "risky" | "failing";
export type Role = "owner" | "renter" | "admin";

export interface User { id: number; username: string; role: Role; owner_ref: string | null; created: number }
export interface PriceStats { open: number; last: number; high: number; low: number; change_pct: number }
export interface ListingRow {
  id: string; model: string; region: string; owner: string; age_months: number;
  verdict: Verdict | null; score: number | null; fit_for: string[]; synthetic: boolean;
  second_opinion_disagrees: boolean; price: PriceStats; spark: number[];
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
export interface GpuDetail {
  id: string; model: string; age_months: number; power_on_hours: number;
  listing: { buy_usd: number; rent_per_hr: number; owner: string; region: string };
  sla_id: string; sla_text: string; days: Day[]; events: GpuEvent[]; report: Report | null;
  synthetic: boolean; not_measured: string[]; collected: { from: string; to: string; samples: number } | null;
  series: { rent: number[]; buy: number[] }; stats: { rent: PriceStats; buy: PriceStats }; renter_scope: Scope;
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
export interface Terms {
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
export interface OwnerGpu extends ListingRow { rentals: number; rental_income: number }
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
