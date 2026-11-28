import { useState } from "react";
import { Bot, CheckCircle2, Clock, Play, RefreshCw, ShieldAlert, TriangleAlert, XCircle } from "lucide-react";
import { api, fmtTime, type ReadinessReport } from "../lib/api";
import { useAction, useApi } from "../lib/hooks";
import { Badge, Card, ErrorText, Skeleton } from "./ui";

const V = {
  ready: { tone: "good" as const, label: "Ready", Icon: CheckCircle2 },
  ready_with_warnings: { tone: "warn" as const, label: "Ready, with warnings", Icon: TriangleAlert },
  not_ready: { tone: "bad" as const, label: "Not ready", Icon: XCircle },
};
const AREAS = ["security", "network", "sla", "health", "trust", "placement", "ownership", "availability", "purchase", "support", "scope"];

export interface ReadinessTarget { kind: "rental" | "deal" | "cluster" | "pool" | "gpus"; id?: string; intent?: "rent" | "buy"; count?: number; need_fabric?: boolean }

/** Runs the readiness check (code decides each check; the AI writes the analysis). Auto runs show in history. */
export function Readiness({ target, title = "Readiness check" }: { target: ReadinessTarget; title?: string }) {
  const party = target.kind === "rental" || target.kind === "deal";
  const hist = useApi<ReadinessReport[]>(party ? `/api/readiness/${target.kind}/${target.id}` : null);
  const [now, setNow] = useState<ReadinessReport | null>(null);
  const [needFabric, setNeedFabric] = useState(!!target.need_fabric);
  const [count, setCount] = useState(target.count ?? 8);
  const run = useAction(async () => setNow(await api<ReadinessReport>("/api/readiness", {
    kind: target.kind, id: target.id, intent: target.intent ?? "rent", count, need_fabric: needFabric })));
  const r = now ?? hist.data?.[0] ?? null;
  const v = r ? V[r.verdict] : null;
  const failsFirst = r ? [...r.checks].sort((a, b) => (b.status === "fail" ? 2 : b.status === "warn" ? 1 : 0) - (a.status === "fail" ? 2 : a.status === "warn" ? 1 : 0)
    || AREAS.indexOf(a.area) - AREAS.indexOf(b.area)) : [];
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><ShieldAlert size={16} />{title}</span>}
      right={<span className="small muted">{party ? "Runs automatically on every change and every 15 min" : "Run before you rent or buy"}</span>}>
      <div className="stack" style={{ gap: 14 }}>
        <div className="row">
          {!party && <>
            <input className="input num" style={{ width: 90 }} type="number" min={1} value={count} onChange={e => setCount(+e.target.value || 1)} aria-label="GPUs" />
            <span className="small muted">GPUs</span>
            <label className="check"><input type="checkbox" checked={needFabric} onChange={e => setNeedFabric(e.target.checked)} />One training job (needs a shared fabric)</label>
          </>}
          <button className="btn primary" disabled={run.busy} onClick={() => run.run()}>{run.busy ? <RefreshCw size={14} className="spin" /> : <Play size={14} />}{run.busy ? "Checking…" : "Run check now"}</button>
        </div>
        <ErrorText error={run.error} />
        {hist.loading && !r && <Skeleton rows={3} />}
        {!r && !hist.loading && <div className="small muted">No check yet.</div>}
        {r && v && (
          <>
            <div className="verdict-box" style={{ alignItems: "flex-start" }}>
              <v.Icon size={30} color={`var(--${v.tone === "good" ? "good" : v.tone === "warn" ? "warn" : "bad"})`} />
              <div className="stack" style={{ gap: 6, flex: 1 }}>
                <div className="row"><b style={{ fontSize: 17 }}>{v.label}</b>
                  <span className="small muted">{r.checks.filter(c => c.status === "fail").length} fail · {r.checks.filter(c => c.status === "warn").length} warn · {r.checks.filter(c => c.status === "pass").length} pass</span></div>
                <div style={{ fontSize: 14.5 }}><Bot size={14} style={{ verticalAlign: -2, marginRight: 6 }} />{r.analysis.summary}</div>
                {r.analysis.actions.length > 0 && <ol className="small" style={{ margin: "4px 0 0", paddingLeft: 20 }}>{r.analysis.actions.map((a, i) => <li key={i}>{a}</li>)}</ol>}
                <div className="faint small"><Clock size={11} style={{ verticalAlign: -1 }} /> {fmtTime(r.time)} · {r.trigger} · analysis by {r.analysis.source}{r.allocation ? ` · ${r.allocation}` : ""}</div>
              </div>
            </div>
            <div className="table-wrap"><table className="tbl small">
              <thead><tr><th>Result</th><th>Area</th><th>Check</th><th>What we found</th><th>How to fix</th></tr></thead>
              <tbody>{failsFirst.map((c, i) => (
                <tr key={i}><td><Badge tone={c.status === "pass" ? "good" : c.status === "warn" ? "warn" : "bad"}>{c.status}</Badge></td>
                  <td className="muted" style={{ textTransform: "capitalize" }}>{c.area}</td><td>{c.check}</td>
                  <td style={{ whiteSpace: "normal", minWidth: 240 }}>{c.detail}</td><td className="muted" style={{ whiteSpace: "normal", minWidth: 180 }}>{c.fix}</td></tr>))}</tbody>
            </table></div>
            {hist.data && hist.data.length > 1 && (
              <details><summary className="small muted" style={{ cursor: "pointer" }}>Earlier checks ({hist.data.length - 1})</summary>
                <div className="stack" style={{ gap: 4, marginTop: 8 }}>{hist.data.slice(now ? 0 : 1).map((h, i) => (
                  <div key={i} className="small row"><Badge tone={V[h.verdict].tone}>{V[h.verdict].label}</Badge><span className="faint">{fmtTime(h.time)} · {h.trigger}</span></div>))}</div>
              </details>)}
          </>
        )}
      </div>
    </Card>
  );
}
