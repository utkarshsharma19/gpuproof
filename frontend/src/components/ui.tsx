import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import type { Verdict } from "../lib/api";

type Tone = "good" | "warn" | "serious" | "bad" | "neutral" | "info";

const VERDICT_TONE: Record<Verdict, Tone> = { healthy: "good", watch: "warn", risky: "serious", failing: "bad" };
const STATUS_TONE: Record<string, Tone> = {
  accepted: "good", narrowed: "warn", refused: "bad", ok: "good", breach: "bad",
  active: "good", proposed: "warn", draft: "neutral", compliant: "good", in_breach: "bad",
};

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

export function VerdictBadge({ v }: { v: Verdict | null | undefined }) {
  if (!v) return <Badge>not scanned</Badge>;
  return <Badge tone={VERDICT_TONE[v]}>{v}</Badge>;
}

export function StatusBadge({ s }: { s: string }) {
  return <Badge tone={STATUS_TONE[s] ?? "neutral"}>{s.replace("_", " ")}</Badge>;
}

/** Health as a battery. The fill and the number are both the health score. */
export function Battery({ score, size = "sm" }: { score: number | null | undefined; size?: "sm" | "lg" }) {
  if (score == null) return <span className="faint small">no report</span>;
  const p = Math.max(0, Math.min(100, Math.round(score)));
  const color = p >= 75 ? "var(--good)" : p >= 50 ? "var(--warn)" : p >= 30 ? "var(--serious)" : "var(--bad)";
  const [w, h] = size === "lg" ? [72, 32] : [34, 16];
  const inner = w - 6;
  return (
    <span className={`battery ${size === "lg" ? "lg" : ""}`} role="img" aria-label={`Health ${p} percent`} title={`Health ${p}%`}>
      <svg width={w + 4} height={h} viewBox={`0 0 ${w + 4} ${h}`} aria-hidden>
        <rect x={1} y={1} width={w} height={h - 2} rx={size === "lg" ? 5 : 3.5} fill="none" stroke="var(--border-strong)" strokeWidth={1.5} />
        <rect x={w + 1} y={h / 2 - h / 6} width={3} height={h / 3} rx={1} fill="var(--border-strong)" />
        <rect x={3} y={3} width={Math.max(0.5, (inner * p) / 100)} height={h - 6} rx={size === "lg" ? 3 : 2} fill={color} />
      </svg>
      <span className="pct">{p}%</span>
    </span>
  );
}

export function Card({ title, right, children, pad = true, className = "" }:
  { title?: ReactNode; right?: ReactNode; children: ReactNode; pad?: boolean; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {title && <div className="card-h"><h2>{title}</h2>{right && <div className="right">{right}</div>}</div>}
      {pad ? <div className="card-b">{children}</div> : children}
    </section>
  );
}

export function Stat({ label, value, hint, icon }: { label: string; value: ReactNode; hint?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="card stat">
      <div className="label">{icon}{label}</div>
      <div className="value num">{value}</div>
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}

export function Callout({ tone = "info", children }: { tone?: "good" | "warn" | "bad" | "info"; children: ReactNode }) {
  const Icon = { good: CheckCircle2, warn: AlertTriangle, bad: XCircle, info: Info }[tone];
  return <div className={`callout ${tone}`}><Icon size={16} /><div>{children}</div></div>;
}

export function Empty({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return <div className="empty">{icon}<div style={{ fontWeight: 600, color: "var(--text)" }}>{title}</div>{children && <div className="small" style={{ marginTop: 6 }}>{children}</div>}</div>;
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return <div className="stack">{Array.from({ length: rows }, (_, i) => <div key={i} className="skeleton" style={{ width: `${90 - i * 12}%` }} />)}</div>;
}

export function ErrorText({ error }: { error: string | null | undefined }) {
  return error ? <div className="err small" role="alert">{error}</div> : null;
}

const LEVEL_TEXT = ["Unsigned upload", "Signed agent", "Signed + consistent", "Signed + consistent + challenge passed", "Hardware-attested (confidential VM + NVIDIA GPU)"];

/** Verification level of a GPU's telemetry. Synthetic demo GPUs show "demo data". */
export function LevelBadge({ level, synthetic }: { level: number | null | undefined; synthetic?: boolean }) {
  if (synthetic) return <span className="tag" title="Synthetic demo data, not verified">demo data</span>;
  const l = level ?? 0;
  const tone = l >= 3 ? "good" : l === 2 ? "info" : l === 1 ? "warn" : "bad";
  return <span className={`badge ${tone}`} title={LEVEL_TEXT[l]}>{l === 4 ? "L4 hardware-attested" : `Verified L${l}`}</span>;
}

export function CheckList({ checks }: { checks: { check: string; status: string; detail: string }[] }) {
  return (
    <div className="stack" style={{ gap: 6 }}>
      {checks.map(c => (
        <div key={c.check} className="row" style={{ alignItems: "flex-start", gap: 10 }}>
          <Badge tone={c.status === "pass" ? "good" : c.status === "warn" ? "warn" : "bad"}>{c.status}</Badge>
          <div><b style={{ textTransform: "capitalize" }}>{c.check}</b><div className="small muted">{c.detail}</div></div>
        </div>
      ))}
    </div>
  );
}

/** Horizontal step tracker for a lifecycle. */
export function Steps({ steps, current, failed }: { steps: string[]; current: number; failed?: boolean }) {
  return (
    <div className="steps">
      {steps.map((s, i) => (
        <div key={s} className={`step ${i < current ? "done" : i === current ? (failed ? "failed" : "now") : ""}`}>
          <span className="step-dot">{i < current ? "✓" : i + 1}</span><span className="step-label">{s}</span>
        </div>
      ))}
    </div>
  );
}
