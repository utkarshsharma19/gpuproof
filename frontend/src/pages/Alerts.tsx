import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AlertOctagon, AlertTriangle, Bell, Bot, Check, CheckCircle2, Info, Network, Radio } from "lucide-react";
import { api, fmtTime } from "../lib/api";
import { useAuth } from "../lib/auth";
import { Page } from "../components/Layout";
import { Badge, Callout, Card, Empty, ErrorText, Skeleton } from "../components/ui";
import { LineChart } from "../components/charts";

export interface Alert {
  id: string; gpu_id: string; model: string | null; rule: string; severity: "info" | "warn" | "serious" | "critical";
  status: "open" | "acked" | "resolved"; title: string; detail: string; evidence: Record<string, unknown>; sla_breach: boolean;
  rental_id: string | null; opened: number; updated: number; resolved: number | null; read: boolean; you_own: boolean;
  ai: { explanation?: string; sla_impact?: string; action?: string; audience_owner?: string; audience_renter?: string; model?: string; error?: string } | null;
}

const SEV = {
  critical: { tone: "bad", icon: AlertOctagon, label: "Critical" },
  serious: { tone: "serious", icon: AlertTriangle, label: "Serious" },
  warn: { tone: "warn", icon: AlertTriangle, label: "Warning" },
  info: { tone: "info", icon: Info, label: "Info" },
} as const;

/** Polls while mounted; used by the Alerts page and inline on GPU / rental pages. */
export function useAlerts(query: string, every = 10000) {
  const [data, setData] = useState<{ alerts: Alert[]; unread: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api<{ alerts: Alert[]; unread: number }>(`/api/alerts?${query}`).then(d => { if (alive) { setData(d); setError(null); } })
      .catch(e => alive && setError(String(e.message ?? e)));
    load();
    const t = setInterval(load, every);
    return () => { alive = false; clearInterval(t); };
  }, [query, every]);
  return { data, error, reload: () => api<{ alerts: Alert[]; unread: number }>(`/api/alerts?${query}`).then(setData) };
}

export default function Alerts() {
  const { user } = useAuth();
  const [status, setStatus] = useState<"open" | "all">("open");
  const { data, error, reload } = useAlerts(`status=${status}`);
  if (!user) return <Page title="Alerts"><Callout tone="info"><Link to="/login?next=/alerts">Log in</Link> to see alerts.</Callout></Page>;
  return (
    <Page title="Alerts" sub="Code watches every signed reading as it arrives and checks every minute for machines that go quiet. The AI explains each new alert and what it means under the SLA."
      actions={<div className="seg">{(["open", "all"] as const).map(k => <button key={k} className={status === k ? "on" : ""} onClick={() => setStatus(k)}>{k === "open" ? "Open" : "All, incl. resolved"}</button>)}</div>}>
      <div className="row small muted" style={{ gap: 8 }}><Radio size={14} className="pulse" /> Live: refreshes every 10 seconds.</div>
      <ErrorText error={error} />
      {!data ? <Skeleton rows={4} /> : data.alerts.length === 0 ? (
        <Card><Empty icon={<CheckCircle2 size={26} />} title={status === "open" ? "No open alerts" : "No alerts yet"}>
          Alerts appear here when a GPU you own or rent runs over the SLA temperature, logs memory or Xid errors, slows itself down, or stops sending data.</Empty></Card>
      ) : <div className="stack" style={{ gap: 12 }}>{data.alerts.map(a => <AlertCard key={a.id} a={a} onAck={reload} />)}</div>}
    </Page>
  );
}

export function AlertCard({ a, onAck, compact = false }: { a: Alert; onAck?: () => void; compact?: boolean }) {
  const s = SEV[a.severity];
  const Icon = s.icon;
  const [err, setErr] = useState<string | null>(null);
  const ack = async () => { try { await api(`/api/alerts/${a.id}/ack`, {}); onAck?.(); } catch (e) { setErr(String((e as Error).message)); } };
  const resolved = a.status === "resolved";
  return (
    <div className={`alert-card sev-${a.severity} ${resolved ? "resolved" : ""} ${a.read ? "" : "unread"}`}>
      <div className="alert-head">
        <Icon size={18} className="alert-icon" aria-hidden />
        <div style={{ minWidth: 0 }}>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <Badge tone={resolved ? "good" : s.tone}>{resolved ? "Resolved" : s.label}</Badge>
            {a.sla_breach && !resolved && <Badge tone="bad">SLA breach</Badge>}
            {a.status === "acked" && <Badge tone="neutral">acknowledged by owner</Badge>}
            <b>{a.title}</b>
          </div>
          <div className="small muted" style={{ marginTop: 3 }}>
            {a.model} · <Link to={a.you_own ? `/owner?gpu=${a.gpu_id}&tab=live` : a.rental_id ? `/rentals/${a.rental_id}` : `/?gpu=${a.gpu_id}`} className="mono">{a.gpu_id}</Link>
            {a.rental_id && <> · rental <Link to={`/rentals/${a.rental_id}`} className="mono">{a.rental_id}</Link></>} · opened {fmtTime(a.opened)}{resolved && a.resolved ? ` · resolved ${fmtTime(a.resolved)}` : ` · updated ${fmtTime(a.updated)}`}
          </div>
        </div>
        {!resolved && !a.read && onAck && <button className="btn sm" onClick={ack} style={{ marginLeft: "auto", flexShrink: 0 }}><Check size={13} />{a.you_own ? "Acknowledge" : "Mark read"}</button>}
      </div>
      {!compact && <div className="small" style={{ margin: "8px 0 0 28px" }}>{a.detail}
        {Object.keys(a.evidence).length > 0 && <span className="mono faint"> · {Object.entries(a.evidence).map(([k, v]) => `${k}=${v}`).join("  ")}</span>}</div>}
      {a.ai && (a.ai.error ? <div className="small faint" style={{ margin: "8px 0 0 28px" }}>{a.ai.error}</div> : (
        <div className="alert-ai">
          <div className="row small faint" style={{ gap: 6, marginBottom: 4 }}><Bot size={13} />AI explanation{a.ai.model ? ` · ${a.ai.model === "mock" ? "offline mock" : a.ai.model.replace("openai/", "OpenAI ")}` : ""}</div>
          <div className="small">{a.ai.explanation}</div>
          {!compact && <div className="alert-ai-grid small">
            <span className="faint">SLA</span><span>{a.ai.sla_impact}</span>
            <span className="faint">Do this</span><span>{a.ai.action}</span>
            {(a.you_own ? a.ai.audience_owner : a.ai.audience_renter) && <><span className="faint">For you</span><span>{a.you_own ? a.ai.audience_owner : a.ai.audience_renter}</span></>}
          </div>}
        </div>))}
      {!a.ai && !resolved && <div className="small faint" style={{ margin: "8px 0 0 28px" }}>AI explanation on its way…</div>}
      <ErrorText error={err} />
    </div>
  );
}

interface LivePoint { t: string; temp_c: number | null; power_w: number | null; util_pct: number | null; ecc_corr_total: number | null }
interface Live { real: boolean; points: LivePoint[]; last_data: number | null; access_agent: number | null; limit_c: number | null; alerts: Alert[]; rented: boolean }

/** Live readings from the newest signed batches, plus this GPU's open alerts. Polls every 10 s. */
export function LivePanel({ gid }: { gid: string }) {
  const [d, setD] = useState<Live | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api<Live>(`/api/gpus/${encodeURIComponent(gid)}/live`).then(x => alive && setD(x)).catch(e => alive && setErr(String(e.message ?? e)));
    load();
    const t = setInterval(load, 10000);
    return () => { alive = false; clearInterval(t); };
  }, [gid]);
  if (err) return <ErrorText error={err} />;
  if (!d) return <Skeleton rows={4} />;
  if (!d.real) return <Callout tone="info">Demo GPU: there is no machine streaming data. Live view works for GPUs with the GPUProof agent.</Callout>;
  const last = d.points[d.points.length - 1];
  const ago = (t: number | null) => !t ? "never" : `${Math.max(0, Math.round((Date.now() / 1000 - t) / 60))} min ago`;
  const label = (i: number) => d.points[i]?.t.slice(11, 19) ?? "";
  return (
    <div className="stack" style={{ gap: 14 }}>
      <div className="row small" style={{ gap: 16, flexWrap: "wrap" }}>
        <span className="row" style={{ gap: 6 }}><Radio size={14} className={d.last_data && Date.now() / 1000 - d.last_data < 900 ? "pulse" : ""} />Last data {ago(d.last_data)}</span>
        <span className="muted">Access agent: {d.access_agent ? ago(d.access_agent) : "not running"}</span>
        {last && <span className="muted num">Now: {last.temp_c ?? "–"} C · {last.power_w ?? "–"} W · {last.util_pct ?? "–"}% busy</span>}
        <span className="muted">{d.rented ? "Rented now" : "Not rented"}</span>
      </div>
      {d.points.length > 1 ? <>
        <LineChart series={[{ name: "Temperature C", values: d.points.map(p => p.temp_c ?? 0) }]} fmt={v => `${v.toFixed(0)} C`} height={170}
          xLabel={label} ariaLabel="Live GPU temperature" refLines={d.limit_c ? [{ value: d.limit_c, label: `SLA limit ${d.limit_c} C` }] : []} />
        <LineChart series={[{ name: "Power W", values: d.points.map(p => p.power_w ?? 0) }, { name: "Busy %", values: d.points.map(p => p.util_pct ?? 0) }]}
          fmt={v => v.toFixed(0)} height={150} xLabel={label} ariaLabel="Live power and utilization" />
      </> : <div className="small muted">Waiting for readings…</div>}
      <NetworkWitness gid={gid} />
      <div>
        <div className="section-title row" style={{ gap: 6 }}><Bell size={13} />Open alerts</div>
        {d.alerts.length === 0 ? <div className="small muted">None. Rules check every new batch and every minute.</div>
          : <div className="stack" style={{ gap: 8 }}>{d.alerts.map(a => <AlertCard key={a.id} a={a} compact />)}</div>}
      </div>
    </div>
  );
}


interface Witness {
  enabled: boolean; error?: string; ips?: string[]; seen?: boolean; in_bps?: number; out_bps?: number; window_minutes?: number; time?: number;
  peers?: { src: string; dst: string; bps: number; protocol: string; pct?: number }[];
  anomalies?: Record<string, unknown>[]; anomaly_summary?: string; confidence_note?: string; privacy_note?: string; note?: string; viewer?: string;
}
const mbps = (b?: number) => b === undefined ? "–" : b >= 1e9 ? `${(b / 1e9).toFixed(2)} Gbit/s` : b >= 1e6 ? `${(b / 1e6).toFixed(1)} Mbit/s` : `${Math.round(b / 1e3)} kbit/s`;

/** What the network itself (sFlow via FlowMind's MCP server) says about this machine. Independent of our agent. */
export function NetworkWitness({ gid }: { gid: string }) {
  const [w, setW] = useState<Witness | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api<Witness>(`/api/gpus/${encodeURIComponent(gid)}/network`).then(x => alive && setW(x)).catch(() => {});
    load();
    const t = setInterval(load, 30000);
    return () => { alive = false; clearInterval(t); };
  }, [gid]);
  if (!w) return null;
  return (
    <div>
      <div className="section-title row" style={{ gap: 6 }}><Network size={13} />Network, seen by FlowMind</div>
      {!w.enabled ? <div className="small muted">Not connected. With a FlowMind collector on the owner's network, the switches' own traffic data shows here, independent of GPUProof's agent.</div>
        : w.error ? <div className="small muted">{w.error}</div> : (
        <div className="stack" style={{ gap: 8 }}>
          <div className="row small" style={{ gap: 18, flexWrap: "wrap" }}>
            <span>{w.seen ? <Badge tone="good">seen on the network</Badge> : <Badge tone="warn">not seen</Badge>}</span>
            <span className="num">In <b>{mbps(w.in_bps)}</b></span><span className="num">Out <b>{mbps(w.out_bps)}</b></span>
            <span className="faint">last {w.window_minutes} min · {w.ips?.join(", ")}</span>
          </div>
          {w.peers && w.peers.length > 0 && (
            <div className="table-wrap"><table className="tbl small">
              <thead><tr><th>From</th><th>To</th><th>Protocol</th><th className="r">Rate</th></tr></thead>
              <tbody>{w.peers.slice(0, 5).map((p, i) => <tr key={i}><td className="mono">{p.src}</td><td className="mono">{p.dst}</td><td>{p.protocol}</td><td className="r num">{mbps(p.bps)}</td></tr>)}</tbody>
            </table></div>)}
          <div className="small muted">{w.anomaly_summary}{w.confidence_note ? ` · ${w.confidence_note}` : ""}</div>
          {(w.privacy_note || w.note) && <div className="small faint">{w.privacy_note || w.note}</div>}
        </div>)}
    </div>
  );
}
