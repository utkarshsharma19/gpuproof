import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Activity, CircleDollarSign, FileUp, HeartPulse, History, Lock, Server, Shield, Upload } from "lucide-react";
import { api, fmtMoney, fmtTime, type Earnings, type GpuDetail, type OwnerGpu, type Rule, type Scope } from "../lib/api";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Battery, Callout, Card, Empty, ErrorText, Skeleton, Stat, VerdictBadge } from "../components/ui";
import { LineChart } from "../components/charts";
import { HealthReport, TelemetryTable } from "../components/HealthReport";
import { scopeText } from "../components/NetworkRules";

type Tab = "health" | "security" | "earnings";

export default function Owner() {
  const [params, setParams] = useSearchParams();
  const { data, reload } = useApi<{ owner: string; gpus: OwnerGpu[] }>("/api/owner/gpus");
  const selected = params.get("gpu");
  const tab = (params.get("tab") as Tab) || "health";
  const uploading = params.get("upload") === "1";
  const go = (p: Record<string, string>) => setParams(p);
  const gpus = useMemo(() => [...(data?.gpus ?? [])].sort((a, b) => Number(a.synthetic) - Number(b.synthetic) || a.id.localeCompare(b.id)), [data]);
  useEffect(() => { if (!selected && !uploading && gpus.length) go({ gpu: gpus[0].id, tab: "health" }); }, [gpus]); // eslint-disable-line

  const income = gpus.reduce((a, g) => a + g.rental_income, 0);
  const avg = gpus.filter(g => g.score != null);
  return (
    <Page title="My GPUs" sub={data ? `Owner account ${data.owner}` : undefined}
      actions={<button className="btn primary" onClick={() => go({ upload: "1" })}><Upload size={15} />Upload real telemetry</button>}>
      <div className="grid g4">
        <Stat label="GPUs listed" value={gpus.length} hint={`${gpus.filter(g => !g.synthetic).length} with real telemetry`} icon={<Server size={14} />} />
        <Stat label="Average health" value={avg.length ? <Battery score={avg.reduce((a, g) => a + (g.score ?? 0), 0) / avg.length} /> : "–"} icon={<HeartPulse size={14} />} />
        <Stat label="Rentals" value={gpus.reduce((a, g) => a + g.rentals, 0)} icon={<Activity size={14} />} />
        <Stat label="Rental income (mock)" value={fmtMoney(income)} icon={<CircleDollarSign size={14} />} />
      </div>
      <div className="grid g-side">
        <Card title="Fleet" pad={false}>
          {!data ? <div className="card-b"><Skeleton /></div> : gpus.length === 0 ? <Empty icon={<Server size={26} />} title="No GPUs yet">Upload a telemetry log to list your first GPU.</Empty> :
            <div style={{ maxHeight: "calc(100vh - 300px)", overflowY: "auto" }}>
              {gpus.map(g => (
                <div key={g.id} className={`list-item ${g.id === selected ? "active" : ""}`} onClick={() => go({ gpu: g.id, tab })}>
                  <Battery score={g.score} />
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>{g.model}</div>
                    <div className="faint small mono">{g.id} {!g.synthetic && <span className="tag real">real</span>}</div>
                  </div>
                  <VerdictBadge v={g.verdict} />
                </div>
              ))}
            </div>}
        </Card>
        {uploading ? <UploadPanel onDone={id => { reload(); go({ gpu: id, tab: "health" }); }} />
          : selected ? <GpuPanel id={selected} tab={tab} setTab={t => go({ gpu: selected, tab: t })} onChange={reload} />
          : <Card><Empty title="Pick a GPU" /></Card>}
      </div>
    </Page>
  );
}

function GpuPanel({ id, tab, setTab, onChange }: { id: string; tab: Tab; setTab: (t: Tab) => void; onChange: () => void }) {
  const { data: g, reload } = useApi<GpuDetail>(`/api/gpus/${encodeURIComponent(id)}`);
  const tabs: [Tab, string, typeof Shield][] = [["health", "Health", HeartPulse], ["security", "Network security", Shield], ["earnings", "Earnings", CircleDollarSign]];
  return (
    <section className="card">
      <div className="card-h">
        <div><h2>{g?.model ?? "…"}</h2><div className="faint small mono">{id} · {g?.synthetic === false ? "real telemetry" : "synthetic"}</div></div>
        {g?.report && <div className="right"><Battery score={g.report.score} /></div>}
      </div>
      <div className="tabs">{tabs.map(([k, label, Icon]) => <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}><Icon size={15} />{label}</button>)}</div>
      <div className="card-b">
        {!g ? <Skeleton rows={6} /> : tab === "health" ? <HealthTab g={g} onChecked={() => { reload(); onChange(); }} />
          : tab === "security" ? <SecurityTab gid={id} /> : <EarningsTab gid={id} />}
      </div>
    </section>
  );
}

function HealthTab({ g, onChecked }: { g: GpuDetail; onChecked: () => void }) {
  const check = useAction(async () => { await api(`/api/owner/gpus/${encodeURIComponent(g.id)}/check`, {}); onChecked(); });
  return (
    <div className="stack" style={{ gap: 16 }}>
      {!g.synthetic && (
        <div className="row">
          <button className="btn primary" disabled={check.busy} onClick={() => check.run()}><HeartPulse size={15} />{check.busy ? "Checking…" : g.report ? "Run health check again" : "Run health check"}</button>
          <span className="small muted">One model call. Every number it cites is re-checked by code.</span>
        </div>
      )}
      <ErrorText error={check.error} />
      {g.collected && <Callout tone="info">Real telemetry: {g.collected.samples} samples from {new Date(g.collected.from).toLocaleString()} to {new Date(g.collected.to).toLocaleString()}.</Callout>}
      <HealthReport report={g.report} gpu={g} />
      <TelemetryTable gpu={g} />
    </div>
  );
}

interface OwnerPolicy { owner_rules: Rule[]; owner_text: string; scope: Scope; version: number; preview: string;
  changes: { time: number; party: string; text: string; result: string }[] }

function SecurityTab({ gid }: { gid: string }) {
  const { data, set } = useApi<OwnerPolicy>(`/api/owner/gpus/${encodeURIComponent(gid)}/policy`);
  const [text, setText] = useState("");
  const [scope, setScope] = useState<Scope | null>(null);
  useEffect(() => { if (data) { setText(data.owner_text); setScope(data.scope); } }, [data]);
  const save = useAction(async (body: object) => set(await api<OwnerPolicy>(`/api/owner/gpus/${encodeURIComponent(gid)}/policy`, body)));
  if (!data || !scope) return <Skeleton rows={6} />;
  const sc = (k: keyof Scope, v: unknown) => setScope({ ...scope, [k]: v });
  return (
    <div className="stack" style={{ gap: 20 }}>
      <div>
        <div className="section-title"><Lock size={13} />Owner security rules · only you can change these</div>
        <label className="field"><span>Write them in plain English. They always beat anything a renter asks for.</span>
          <textarea className="input" value={text} maxLength={1500} onChange={e => setText(e.target.value)}
            placeholder="Block inbound port 3389. Block all traffic from 10.0.0.0/8. Block outbound SMTP port 25." /></label>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn primary" disabled={save.busy} onClick={() => save.run({ text })}>Save security rules</button>
          <span className="small faint">Version {data.version}</span>
        </div>
        {data.owner_rules.length > 0 && <ul className="small" style={{ margin: "12px 0 0", paddingLeft: 20 }}>
          {data.owner_rules.map(r => <li key={r.id}>{r.action === "deny" ? "Block" : "Allow"} {r.direction} {r.protocol === "any" ? "all traffic" : r.protocol.toUpperCase()} {r.ports !== "any" && `port ${r.ports}`} {r.direction === "inbound" ? "from" : "to"} {r.peer.type === "any" ? "anywhere" : r.peer.value} <span className="faint">— “{r.source_text}”</span></li>)}
        </ul>}
      </div>
      <hr className="sep" />
      <div>
        <div className="section-title"><Shield size={13} />What renters may change</div>
        <div className="grid g2">
          <label className="field"><span>Inbound ports renters may open</span>
            <input className="input mono" value={scope.inbound_ports} onChange={e => sc("inbound_ports", e.target.value)} />
            <span className="help">Example: 22,8000-8999</span></label>
          <label className="field"><span>Smallest network renters may allow</span>
            <select className="input" value={scope.min_prefix} onChange={e => sc("min_prefix", +e.target.value)}>
              {[8, 16, 20, 24, 28, 32].map(p => <option key={p} value={p}>/{p} {p === 32 ? "(single IP only)" : `(up to ${(2 ** (32 - p)).toLocaleString()} addresses)`}</option>)}
            </select></label>
        </div>
        <div className="row" style={{ marginTop: 12, gap: 18 }}>
          {(["tcp", "udp"] as const).map(p => (
            <label key={p} className="check"><input type="checkbox" checked={scope.protocols.includes(p)}
              onChange={e => sc("protocols", e.target.checked ? [...scope.protocols, p] : scope.protocols.filter(x => x !== p))} />Allow {p.toUpperCase()}</label>))}
          <label className="check"><input type="checkbox" checked={scope.require_specific_source} onChange={e => sc("require_specific_source", e.target.checked)} />Never open a port to the whole internet</label>
          <label className="check"><input type="checkbox" checked={scope.renter_may_change_outbound} onChange={e => sc("renter_may_change_outbound", e.target.checked)} />Renters may set outbound rules</label>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn" disabled={save.busy || scope.protocols.length === 0} onClick={() => save.run({ scope })}>Save renter limits</button>
          <span className="small muted">Renters will see: {scopeText(scope)}.</span>
        </div>
      </div>
      <ErrorText error={save.error} />
      <hr className="sep" />
      <div className="grid g2">
        <div><div className="section-title">Baseline policy (no renter rules)</div><pre className="mono small muted" style={{ whiteSpace: "pre-wrap", margin: 0 }}>{data.preview}</pre></div>
        <div><div className="section-title"><History size={13} />Change log</div>
          {data.changes.length === 0 ? <div className="small faint">No changes yet.</div> :
            <div className="stack" style={{ gap: 6 }}>{data.changes.slice(0, 12).map((c, i) => (
              <div key={i} className="small"><span className="faint">{fmtTime(c.time)}</span> · <b style={{ textTransform: "capitalize" }}>{c.party}</b> · {c.result}<div className="faint" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.text}</div></div>))}</div>}
        </div>
      </div>
    </div>
  );
}

function EarningsTab({ gid }: { gid: string }) {
  const [p, setP] = useState({ months: 12, utilization: 0.6, kwh_price: 0.14, fee_pct: 10 });
  const q = new URLSearchParams({ gid, ...Object.fromEntries(Object.entries(p).map(([k, v]) => [k, String(v)])) });
  const { data: e, error } = useApi<Earnings>(`/api/owner/earnings?${q}`);
  const NAMES: Record<string, string> = { lend: "Lend on GPUProof", lend_then_sell: "Lend, then sell", sell_now: "Sell now", idle: "Keep idle" };
  const num = (k: keyof typeof p, v: string) => setP(x => ({ ...x, [k]: Number(v) }));
  return (
    <div className="stack" style={{ gap: 16 }}>
      <div className="grid g4">
        <label className="field"><span>Months</span><input className="input num" type="number" min={1} max={36} value={p.months} onChange={e => num("months", e.target.value)} /></label>
        <label className="field"><span>Rented {Math.round(p.utilization * 100)}% of the time</span><input type="range" min={0} max={1} step={0.05} value={p.utilization} onChange={e => num("utilization", e.target.value)} /></label>
        <label className="field"><span>Electricity $/kWh</span><input className="input num" type="number" min={0} max={2} step={0.01} value={p.kwh_price} onChange={e => num("kwh_price", e.target.value)} /></label>
        <label className="field"><span>Platform fee %</span><input className="input num" type="number" min={0} max={50} value={p.fee_pct} onChange={e => num("fee_pct", e.target.value)} /></label>
      </div>
      <ErrorText error={error} />
      {!e ? <Skeleton rows={6} /> : (
        <>
          <div className="grid g3">
            <Stat label="Income per month" value={fmtMoney(e.per_month.income)} hint="after platform fee" />
            <Stat label="Electricity per month" value={fmtMoney(e.per_month.electricity)} hint={`${e.inputs.watts_under_load} W under load · ${e.inputs.power_source}`} />
            <Stat label="Profit per month from lending" value={<span className={e.per_month.profit >= 0 ? "up" : "down"}>{fmtMoney(e.per_month.profit)}</span>} />
          </div>
          <Callout tone={e.best.startsWith("lend") ? "good" : "info"}>
            Best option after {e.months} months: <b>{NAMES[e.best]}</b> at {fmtMoney(e.series[e.best as keyof Earnings["series"]].at(-1))}.
            {e.inputs.verdict === "failing" && " This GPU is failing, so lending income is set to zero."}
          </Callout>
          <LineChart series={(["lend", "lend_then_sell", "sell_now", "idle"] as const).map(k => ({ name: NAMES[k], values: e.series[k] }))}
            fmt={v => fmtMoney(v)} xLabel={i => `Month ${i + 1}`} ariaLabel="Cumulative profit by option" />
          <details>
            <summary className="small muted" style={{ cursor: "pointer" }}>Assumptions and table view</summary>
            <div className="table-wrap" style={{ marginTop: 10 }}>
              <table className="tbl small">
                <thead><tr><th>Month</th>{Object.values(NAMES).map(n => <th key={n} className="r">{n}</th>)}</tr></thead>
                <tbody>{e.series.lend.map((_, i) => <tr key={i}><td>{i + 1}</td>{(["lend", "lend_then_sell", "sell_now", "idle"] as const).map(k => <td key={k} className="r num">{fmtMoney(e.series[k][i])}</td>)}</tr>)}</tbody>
              </table>
            </div>
            <p className="small faint">Rent rate {fmtMoney(Number(e.inputs.rent_per_hr), true)}/hr, sale price {fmtMoney(Number(e.inputs.sale_price))}, resale loses {e.inputs.monthly_depreciation_pct}% a month, health resale factor {e.inputs.health_resale_factor}. Idle draw 30 W. {e.note}</p>
          </details>
        </>
      )}
    </div>
  );
}

const SLA_TIERS = [["ENT-36", "Enterprise · 36-month warranty"], ["STD-24", "Standard · 24-month warranty"], ["BASIC-12", "Basic · 12-month warranty"]];

function UploadPanel({ onDone }: { onDone: (id: string) => void }) {
  const fmts = useApi<{ name: string; description: string }[]>("/api/ingest/formats");
  const [files, setFiles] = useState<{ name: string; text: string }[]>([]);
  const [m, setM] = useState({ age_months: 12, power_on_hours: 4000, sla_id: "STD-24", buy_usd: 1500, rent_per_hr: 0.35, region: "TX", attest: false });
  const [result, setResult] = useState<{ id: string; model: string; source: string; days: number; events: number; not_measured: string[]; warnings: string[] }[] | null>(null);
  const up = useAction(async () => setResult(await api("/api/owner/upload", { files, ...m })));
  const pick = async (list: FileList | null) => {
    if (!list) return;
    const arr = await Promise.all([...list].slice(0, 4).map(async f => ({ name: f.name, text: await f.text() })));
    setFiles(arr);
  };
  const set = (k: keyof typeof m, v: string | number | boolean) => setM(x => ({ ...x, [k]: v }));
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><FileUp size={16} />Upload real GPU telemetry</span>}>
      <div className="stack" style={{ gap: 16 }}>
        <Callout tone="info">
          Collect logs on the GPU with <span className="mono">scripts/collect_gpu.sh</span> (nvidia-smi), DCGM exporter, sFlow (host-sflow NVML via sflowtool or sFlow-RT),
          a kernel Xid log, or JSON lines. You can add up to 4 files — for example telemetry plus a kernel log — and they are merged. The format is detected automatically.
        </Callout>
        {fmts.data && <div className="row" style={{ gap: 6 }}>{fmts.data.map(f => <span key={f.name} className="tag" title={f.description}>{f.name}</span>)}</div>}
        <label className="field"><span>Log files (max 5 MB total)</span>
          <input className="input" style={{ paddingTop: 6 }} type="file" multiple accept=".csv,.log,.txt,.jsonl,.json,.prom" onChange={e => pick(e.target.files)} /></label>
        {files.length > 0 && <div className="small muted">{files.map(f => `${f.name} (${Math.round(f.text.length / 1024)} KB)`).join(" · ")}</div>}
        <div className="grid g3">
          <label className="field"><span>Age (months)</span><input className="input num" type="number" min={0} value={m.age_months} onChange={e => set("age_months", +e.target.value)} /></label>
          <label className="field"><span>Power-on hours</span><input className="input num" type="number" min={0} value={m.power_on_hours} onChange={e => set("power_on_hours", +e.target.value)} /></label>
          <label className="field"><span>Region</span><input className="input" maxLength={8} value={m.region} onChange={e => set("region", e.target.value)} /></label>
          <label className="field"><span>Sale price (USD)</span><input className="input num" type="number" min={0} value={m.buy_usd} onChange={e => set("buy_usd", +e.target.value)} /></label>
          <label className="field"><span>Rent ($/hr)</span><input className="input num" type="number" min={0} step={0.01} value={m.rent_per_hr} onChange={e => set("rent_per_hr", +e.target.value)} /></label>
          <label className="field"><span>Listing SLA</span><select className="input" value={m.sla_id} onChange={e => set("sla_id", e.target.value)}>{SLA_TIERS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        </div>
        <label className="check"><input type="checkbox" checked={m.attest} onChange={e => set("attest", e.target.checked)} />
          I own this GPU (or have permission), and I have the right to share this telemetry with GPUProof and renters for health and SLA checks.</label>
        <div className="row"><button className="btn primary" disabled={up.busy || !files.length || !m.attest} onClick={() => up.run()}><Upload size={15} />{up.busy ? "Importing…" : "Import and list"}</button></div>
        <ErrorText error={up.error} />
        {result && result.map(r => (
          <Callout key={r.id} tone="good">
            <b>{r.model}</b> imported as <span className="mono">{r.id}</span> from {r.source}: {r.days} day(s), {r.events} error event(s).
            {r.not_measured.length > 0 && <> Not measured: {r.not_measured.join(", ")}.</>}
            {r.warnings.length > 0 && <div className="small faint" style={{ marginTop: 4 }}>{r.warnings.join(" ")}</div>}
            <div style={{ marginTop: 8 }}><button className="btn sm" onClick={() => onDone(r.id)}>Open and run a health check</button></div>
          </Callout>
        ))}
      </div>
    </Card>
  );
}
