import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Activity, BadgeCheck, Boxes, CircleDollarSign, Cpu, FileUp, HeartPulse, History, KeyRound, Lock, Network, Radio, Server, Shield, ShieldCheck, Upload, Users, Zap } from "lucide-react";
import { api, fmtMoney, fmtTime, type Agent, type ListingCheck, type AttestResult, type ClusterSummary, type LedgerEntry, type PlanUnit, type Earnings, type GpuDetail, type OwnerGpu, type RenterRow, type Rule, type Scope } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { LivePanel } from "./Alerts";
import { Badge, Battery, Callout, Card, CheckList, Empty, ErrorText, LevelBadge, Skeleton, Stat, StatusBadge, VerdictBadge } from "../components/ui";
import { Link } from "react-router-dom";
import { LineChart } from "../components/charts";
import { HealthReport, TelemetryTable } from "../components/HealthReport";
import { scopeText } from "../components/NetworkRules";

type Tab = "health" | "live" | "security" | "earnings";

type View = "fleet" | "renters" | "agents" | "clusters" | "plan" | "ledger";

export default function Owner() {
  const [params, setParams] = useSearchParams();
  const { data, reload } = useApi<{ owner: string; gpus: OwnerGpu[] }>("/api/owner/gpus");
  const view = (params.get("view") as View) || "fleet";
  const selected = params.get("gpu");
  const tab = (params.get("tab") as Tab) || "health";
  const go = (p: Record<string, string>) => setParams({ view, ...p });
  const gpus = useMemo(() => [...(data?.gpus ?? [])].sort((a, b) => Number(a.synthetic) - Number(b.synthetic) || a.id.localeCompare(b.id)), [data]);
  useEffect(() => { if (view === "fleet" && !selected && gpus.length) go({ gpu: gpus[0].id, tab: "health" }); }, [gpus, view]); // eslint-disable-line

  const income = gpus.reduce((a, g) => a + g.rental_income, 0);
  const avg = gpus.filter(g => g.score != null);
  const views: [View, string, typeof Server][] = [["fleet", "Fleet", Server], ["plan", "Auto-plan", Network], ["renters", "Renters", Users],
    ["agents", "Verified agents", BadgeCheck], ["clusters", "Clusters", Boxes], ["ledger", "Earnings ledger", CircleDollarSign]];
  return (
    <Page title="My GPUs" sub={data ? `Owner account ${data.owner}` : undefined}>
      <div className="grid g4">
        <Stat label="GPUs" value={gpus.length} hint={`${gpus.filter(g => !g.synthetic).length} verified by agent · ${gpus.filter(g => g.current).length} rented now`} icon={<Server size={14} />} />
        <Stat label="Average health" value={avg.length ? <Battery score={avg.reduce((a, g) => a + (g.score ?? 0), 0) / avg.length} /> : "–"} icon={<HeartPulse size={14} />} />
        <Stat label="Rentals" value={gpus.reduce((a, g) => a + g.rentals, 0)} icon={<Activity size={14} />} />
        <Stat label="Rental income (test mode)" value={fmtMoney(income)} icon={<CircleDollarSign size={14} />} />
      </div>
      <div className="seg" style={{ alignSelf: "flex-start" }}>
        {views.map(([k, l, Icon]) => <button key={k} className={view === k ? "on" : ""} onClick={() => setParams({ view: k })}><Icon size={14} style={{ verticalAlign: -2, marginRight: 6 }} />{l}</button>)}
      </div>
      {view === "plan" ? <PlanView /> : view === "ledger" ? <LedgerView /> : view === "renters" ? <RentersView /> : view === "agents" ? <AgentsView onChange={reload} /> : view === "clusters" ? <OwnerClusters gpus={gpus} onChange={reload} /> : (
        <div className="grid g-side">
          <Card title="Fleet" pad={false}>
            {!data ? <div className="card-b"><Skeleton /></div> : gpus.length === 0 ? <Empty icon={<Server size={26} />} title="No GPUs yet">Enroll a verified agent to list your first GPU.</Empty> :
              <div style={{ maxHeight: "calc(100vh - 330px)", overflowY: "auto" }}>
                {gpus.map(g => (
                  <div key={g.id} className={`list-item ${g.id === selected ? "active" : ""}`} onClick={() => go({ gpu: g.id, tab })}>
                    <Battery score={g.score} />
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontWeight: 550 }}>{g.model}</div>
                      <div className="faint small mono">{g.id}</div>
                      <div className="small" style={{ color: g.current ? "var(--accent)" : "var(--text-3)" }}>
                        {g.current ? <>In use by <b>{g.current.renter}</b>{g.current.state === "awaiting_sla" ? " (SLA pending)" : ""}</> : g.busy ? g.busy : "Idle"}</div>
                    </div>
                    <div className="stack" style={{ gap: 4, alignItems: "flex-end" }}><VerdictBadge v={g.verdict} /><LevelBadge level={g.level} synthetic={g.synthetic} />
                      {g.listing_checks && (g.listing_checks.some(c => c.test_machine) ? <span className="badge info">test machine</span>
                        : g.listing_checks.every(c => c.ok || c.needed_for === "rent") ? <span className="badge good">listed</span> : <span className="badge warn">not listed</span>)}</div>
                  </div>
                ))}
              </div>}
          </Card>
          {selected ? <GpuPanel id={selected} tab={tab} setTab={t => go({ gpu: selected, tab: t })} onChange={reload} /> : <Card><Empty title="Pick a GPU" /></Card>}
        </div>
      )}
    </Page>
  );
}

function RentersView() {
  const { data } = useApi<RenterRow[]>("/api/owner/renters");
  if (!data) return <Skeleton rows={6} />;
  if (!data.length) return <Card><Empty icon={<Users size={26} />} title="No renters yet">When someone rents your GPUs they show up here, with what they use and what they owe.</Empty></Card>;
  return (
    <div className="stack" style={{ gap: 16 }}>
      {data.map(r => (
        <Card key={r.renter} title={<span className="row" style={{ gap: 10 }}><span className="avatar">{r.renter[0]?.toUpperCase()}</span>{r.renter}</span>}
          right={<span className="row small muted" style={{ gap: 14 }}><span>{r.active} active</span><span>{r.gpus.length} GPUs</span><span>{r.gpu_hours.toFixed(1)} GPU-hours</span><b className="num" style={{ color: "var(--text)" }}>{fmtMoney(r.income, true)}</b>
            {r.open_incidents > 0 && <span className="badge bad">{r.open_incidents} open problem{r.open_incidents > 1 ? "s" : ""}</span>}</span>}>
          <div className="table-wrap"><table className="tbl small">
            <thead><tr><th>Rental</th><th>State</th><th>GPUs</th><th className="r">Used / booked</th><th className="r">Earned</th><th>SLA</th><th>Network test</th><th>Problems</th></tr></thead>
            <tbody>{r.rentals.map(x => (
              <tr key={x.id} className="clickable" onClick={() => (location.href = `/rentals/${x.id}`)}>
                <td className="mono">{x.id}</td><td><StatusBadge s={x.state} /></td>
                <td className="mono faint" style={{ whiteSpace: "normal", maxWidth: 260 }}>{x.gpu_ids.slice(0, 4).join(", ")}{x.gpu_ids.length > 4 ? ` +${x.gpu_ids.length - 4}` : ""}</td>
                <td className="r num">{x.usage.hours_used.toFixed(1)} / {x.hours} h</td><td className="r num">{fmtMoney(x.usage.cost_so_far, true)}</td>
                <td>{x.sla ? <StatusBadge s={x.sla.compliance ?? x.sla.status} /> : "–"}</td>
                <td>{x.network_test ? `${x.network_test.passed}/${x.network_test.total}` : <span className="faint">not run</span>}</td>
                <td>{x.incidents.filter(i => i.status !== "resolved").length || <span className="faint">none</span>}</td>
              </tr>))}</tbody>
          </table></div>
        </Card>
      ))}
    </div>
  );
}

function GpuPanel({ id, tab, setTab, onChange }: { id: string; tab: Tab; setTab: (t: Tab) => void; onChange: () => void }) {
  const { data: g, reload } = useApi<GpuDetail>(`/api/gpus/${encodeURIComponent(id)}`);
  const tabs: [Tab, string, typeof Shield][] = [["health", "Health", HeartPulse], ["live", "Live", Radio], ["security", "Network security", Shield], ["earnings", "Earnings", CircleDollarSign]];
  return (
    <section className="card">
      <div className="card-h">
        <div><h2>{g?.model ?? "…"}</h2><div className="faint small mono">{id} · {g?.synthetic === false ? "real telemetry" : "synthetic"}</div></div>
        {g?.report && <div className="right"><Battery score={g.report.score} /></div>}
      </div>
      {g?.listing_checks && <ListingStatus checks={g.listing_checks} />}
      <div className="tabs">{tabs.map(([k, label, Icon]) => <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}><Icon size={15} />{label}</button>)}</div>
      <div className="card-b">
        {!g ? <Skeleton rows={6} /> : tab === "health" ? <HealthTab g={g} onChecked={() => { reload(); onChange(); }} />
          : tab === "live" ? <LivePanel gid={id} /> : tab === "security" ? <SecurityTab gid={id} /> : <EarningsTab gid={id} />}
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

function AgentsView({ onChange }: { onChange: () => void }) {
  const { data: agents, reload } = useApi<Agent[]>("/api/owner/agents");
  const [m, setM] = useState({ public_key: "", label: "", age_months: 12, power_on_hours: 4000, sla_id: "STD-24", buy_usd: 1500, rent_per_hr: 0.35, region: "TX", site: "", fabric: "", attest: false });
  const enroll = useAction(async () => { await api("/api/owner/agents", m); setM({ ...m, public_key: "", label: "", attest: false }); reload(); });
  const set = (k: keyof typeof m, v: string | number | boolean) => setM(x => ({ ...x, [k]: v }));
  return (
    <div className="stack" style={{ gap: 16 }}>
      <NetworkConnect />
      <Card title={<span className="row" style={{ gap: 8 }}><BadgeCheck size={16} />How listing works</span>}>
        <div className="stack" style={{ gap: 10 }}>
          <Callout tone="info">Real GPUs can only be listed through the GPUProof agent. It signs every batch of telemetry and chains it to the last one, so nothing can be edited, dropped or replayed afterwards. The platform then checks the numbers for consistency and can send a live GPU challenge.</Callout>
          <ol className="small" style={{ margin: 0, paddingLeft: 20, lineHeight: 1.8 }}>
            <li><a href="/api/agent/download">Download the agent</a> (one Python file) to the GPU machine. Colab or Kaggle work for trying it out, as test machines only.</li>
            <li>Run <code className="mono">python gpuproof_agent.py keygen</code> and paste the public key below.</li>
            <li>Run <code className="mono">python gpuproof_agent.py collect --minutes 60</code>, then upload <code className="mono">gpuproof_batches.jsonl</code>.</li>
            <li>Optional, for level 3: issue a challenge, run <code className="mono">python gpuproof_agent.py challenge challenge.json</code> on the GPU, upload the result.</li>
            <li>To give renters real access, run as root: <code className="mono">sudo python gpuproof_agent.py serve --server {location.origin} --public-host &lt;this machine's address&gt; --keep-ssh-from &lt;your admin network&gt;</code>. It creates each renter's account with their SSH key, applies the agreed firewall, and removes everything when the rental ends — even if GPUProof is offline.</li>
          </ol>
        </div>
      </Card>
      <Card title="Enroll a machine">
        <div className="stack" style={{ gap: 14 }}>
          <div className="grid g2">
            <label className="field"><span>Agent public key</span><input className="input mono" value={m.public_key} onChange={e => set("public_key", e.target.value)} placeholder="from: python gpuproof_agent.py keygen" /></label>
            <label className="field"><span>Name</span><input className="input" maxLength={60} value={m.label} onChange={e => set("label", e.target.value)} placeholder="e.g. rack-2 node-5" /></label>
          </div>
          <div className="grid g3">
            <label className="field"><span>Age (months)</span><input className="input num" type="number" min={0} value={m.age_months} onChange={e => set("age_months", +e.target.value)} /></label>
            <label className="field"><span>Power-on hours</span><input className="input num" type="number" min={0} value={m.power_on_hours} onChange={e => set("power_on_hours", +e.target.value)} /></label>
            <label className="field"><span>Region</span><input className="input" maxLength={8} value={m.region} onChange={e => set("region", e.target.value)} /></label>
            <label className="field"><span>Site (data center)</span><input className="input" maxLength={60} value={m.site} onChange={e => set("site", e.target.value)} placeholder="e.g. austin-dc1" /></label>
            <label className="field"><span>Fabric</span><input className="input" maxLength={60} value={m.fabric} onChange={e => set("fabric", e.target.value)} placeholder="e.g. ib-pod-3 (blank if none)" />
              <span className="help">Machines with the same fabric name can run one training job together.</span></label>
            <label className="field"><span>Sale price per GPU (USD)</span><input className="input num" type="number" min={0} value={m.buy_usd} onChange={e => set("buy_usd", +e.target.value)} /></label>
            <label className="field"><span>Rent per GPU ($/hr)</span><input className="input num" type="number" min={0} step={0.01} value={m.rent_per_hr} onChange={e => set("rent_per_hr", +e.target.value)} /></label>
            <label className="field"><span>Listing SLA</span><select className="input" value={m.sla_id} onChange={e => set("sla_id", e.target.value)}>{SLA_TIERS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          </div>
          <label className="check"><input type="checkbox" checked={m.attest} onChange={e => set("attest", e.target.checked)} />I own this machine (or have permission) and may share its telemetry with GPUProof and renters for health and SLA checks.</label>
          <div><button className="btn primary" disabled={!m.public_key || !m.label || !m.attest || enroll.busy} onClick={() => enroll.run()}><KeyRound size={15} />Enroll agent</button></div>
          <ErrorText error={enroll.error} />
        </div>
      </Card>
      {agents?.map(a => <AgentCard key={a.agent_id} a={a} onChange={() => { reload(); onChange(); }} />)}
    </div>
  );
}

function AgentCard({ a, onChange }: { a: Agent; onChange: () => void }) {
  const [upload, setUpload] = useState<{ ok: boolean; accepted: number; batches: { seq: number; ok: boolean; problems: string[] }[]; gpus: { id: string; level: number }[] } | null>(null);
  const [chResult, setChResult] = useState<{ ok: boolean; checks: { check: string; status: string; detail: string }[] } | null>(null);
  const up = useAction(async (f: File) => { setUpload(await api(`/api/owner/agents/${a.agent_id}/batches`, { text: await f.text() })); onChange(); });
  const issue = useAction(async () => {
    const ch = await api<object>(`/api/owner/agents/${a.agent_id}/challenge`, {});
    const url = URL.createObjectURL(new Blob([JSON.stringify(ch, null, 1)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = "challenge.json"; link.click(); URL.revokeObjectURL(url);
  });
  const answer = useAction(async (f: File) => { setChResult(await api(`/api/owner/agents/${a.agent_id}/challenge-result`, { result: JSON.parse(await f.text()) })); onChange(); });
  const [att, setAtt] = useState<AttestResult | null>(null);
  const download = (obj: object, name: string) => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 1)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = name; link.click(); URL.revokeObjectURL(url);
  };
  const attCh = useAction(async () => download(await api<object>(`/api/owner/agents/${a.agent_id}/attest/challenge`, {}), "attest_challenge.json"));
  const attUp = useAction(async (f: File) => { setAtt(await api<AttestResult>(`/api/owner/agents/${a.agent_id}/attest`, { bundle: JSON.parse(await f.text()) })); onChange(); });
  const v = a.verification;
  return (
    <Card title={<span className="row" style={{ gap: 10 }}>{a.label}<LevelBadge level={a.level} />
      {(a.meta.ownership as { basis?: string } | undefined)?.basis === "test" && <span className="badge info">test machine</span>}</span>} right={<span className="mono faint small">{a.agent_id}</span>}>
      <OwnershipBox a={a} onChange={onChange} />
      <div className="stack" style={{ gap: 14 }}>
        <div className="small muted">{a.batches} signed batches · {a.gpu_ids.length} GPU{a.gpu_ids.length === 1 ? "" : "s"} listed{v ? ` · data from ${new Date(v.first).toLocaleString()} to ${new Date(v.last).toLocaleString()}` : ""}</div>
        <div className="row">
          <label className="btn"><FileUp size={14} />Upload signed batches<input type="file" accept=".jsonl,.json" hidden onChange={e => e.target.files?.[0] && up.run(e.target.files[0])} /></label>
          <button className="btn" disabled={!a.gpu_ids.length || issue.busy} onClick={() => issue.run()}><Zap size={14} />Get a challenge</button>
          <label className="btn"><Upload size={14} />Upload challenge result<input type="file" accept=".json" hidden onChange={e => e.target.files?.[0] && answer.run(e.target.files[0])} /></label>
        </div>
        <ErrorText error={up.error || issue.error || answer.error} />
        {upload && (upload.ok
          ? <Callout tone="good">Accepted {upload.accepted} signed batches. Listed: {upload.gpus.map(g => `${g.id} (level ${g.level})`).join(", ")}.</Callout>
          : <Callout tone="bad"><b>Rejected — nothing was listed.</b> {upload.batches.filter(b => !b.ok).map(b => `Batch #${b.seq}: ${b.problems.join("; ")}`).join(" ")}</Callout>)}
        {chResult && <Callout tone={chResult.ok ? "good" : "bad"}>{chResult.ok ? "Challenge passed: level 3." : "Challenge failed."}</Callout>}
        {chResult && <CheckList checks={chResult.checks} />}
        {v && <div><div className="section-title">Consistency checks</div><CheckList checks={v.checks} /></div>}
        <hr className="sep" style={{ margin: 0 }} />
        <div className="section-title" style={{ margin: 0 }}><Cpu size={13} />Hardware attestation (level 4)</div>
        <ProtectionPanel p={a.protection} />
        <div className="small muted">For H100-class GPUs in NVIDIA confidential mode, inside an AMD SEV-SNP or Intel TDX confidential VM. Run
          <code className="mono"> python gpuproof_agent.py attest attest_challenge.json</code> inside the VM within 10 minutes.</div>
        {a.attestation && <Callout tone="good">Hardware-attested until {fmtTime(a.attestation.expires)}. <Link to={`/api/attestations/${a.attestation.id}`} target="_blank">Signed result</Link></Callout>}
        <div className="row">
          <button className="btn" disabled={attCh.busy} onClick={() => attCh.run()}><ShieldCheck size={14} />Get attestation challenge</button>
          <label className="btn"><Upload size={14} />Upload attestation.json<input type="file" accept=".json" hidden onChange={e => e.target.files?.[0] && attUp.run(e.target.files[0])} /></label>
        </div>
        <ErrorText error={attCh.error || attUp.error} />
        {att && (<>
          <Callout tone={att.level4 ? "good" : "bad"}>{att.summary}</Callout>
          <div className="table-wrap"><table className="tbl small"><thead><tr><th>Part</th><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
            <tbody>{att.checks.map((c, i) => <tr key={i}><td className="muted" style={{ textTransform: "uppercase" }}>{c.group}</td><td>{c.check}</td>
              <td><Badge tone={c.status === "pass" ? "good" : "bad"}>{c.status}</Badge></td><td style={{ whiteSpace: "normal" }}>{c.detail}</td></tr>)}</tbody></table></div>
        </>)}
        {v?.challenge && <div className="small muted">Last challenge: {v.challenge.device?.name}, {v.challenge.tflops} TFLOPS, {fmtTime(v.challenge.time)}.</div>}
      </div>
    </Card>
  );
}

function OwnerClusters({ gpus, onChange }: { gpus: OwnerGpu[]; onChange: () => void }) {
  const all = useApi<ClusterSummary[]>("/api/clusters");
  const { user } = useAuth();
  const mine = (all.data ?? []).filter(c => c.owner === user?.owner_ref);
  const free = gpus.filter(g => !g.cluster);
  const [pick, setPick] = useState<string[]>([]);
  const [f, setF] = useState({ name: "", fabric: "RoCE v2 200G", expected_busbw_gbps: 80, measured_busbw_gbps: 72, gpus_per_node: 8, for_rent: true, for_sale: false });
  const create = useAction(async () => { await api("/api/owner/clusters", { ...f, gpu_ids: pick }); setPick([]); all.reload(); onChange(); });
  return (
    <div className="stack" style={{ gap: 16 }}>
      <Card title="My clusters" pad={false}>
        {mine.length === 0 ? <Empty icon={<Boxes size={26} />} title="No clusters yet" /> : mine.map(c => (
          <div key={c.id} className="list-item" onClick={() => (location.href = `/clusters/${c.id}`)}>
            <Battery score={c.score} /><div style={{ flex: 1 }}><b>{c.name}</b><div className="faint small">{c.nodes} nodes · {c.gpus} GPUs · {c.available} available · {c.sold} sold</div></div><VerdictBadge v={c.verdict} />
          </div>))}
      </Card>
      <Card title="Group GPUs into a cluster">
        <div className="stack" style={{ gap: 14 }}>
          <div className="grid g3">
            <label className="field"><span>Name</span><input className="input" value={f.name} onChange={e => setF({ ...f, name: e.target.value })} placeholder="e.g. Austin A100 pod" /></label>
            <label className="field"><span>Fabric</span><input className="input" value={f.fabric} onChange={e => setF({ ...f, fabric: e.target.value })} /></label>
            <label className="field"><span>GPUs per node</span><input className="input num" type="number" min={1} max={16} value={f.gpus_per_node} onChange={e => setF({ ...f, gpus_per_node: +e.target.value })} /></label>
            <label className="field"><span>Expected all-reduce GB/s</span><input className="input num" type="number" value={f.expected_busbw_gbps} onChange={e => setF({ ...f, expected_busbw_gbps: +e.target.value })} /></label>
            <label className="field"><span>Measured all-reduce GB/s</span><input className="input num" type="number" value={f.measured_busbw_gbps} onChange={e => setF({ ...f, measured_busbw_gbps: +e.target.value })} /><span className="help">From nccl-tests all_reduce_perf. Shown as owner-stated.</span></label>
            <div className="field"><span>Offer for</span><div className="row"><label className="check"><input type="checkbox" checked={f.for_rent} onChange={e => setF({ ...f, for_rent: e.target.checked })} />Rent</label><label className="check"><input type="checkbox" checked={f.for_sale} onChange={e => setF({ ...f, for_sale: e.target.checked })} />Sale</label></div></div>
          </div>
          <div className="small muted">Pick GPUs ({pick.length} selected):</div>
          <div style={{ maxHeight: 240, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 8 }}>
            {free.map(g => (
              <label key={g.id} className="list-item" style={{ cursor: "pointer" }}>
                <input type="checkbox" checked={pick.includes(g.id)} onChange={e => setPick(p => e.target.checked ? [...p, g.id] : p.filter(x => x !== g.id))} />
                <Battery score={g.score} /><span style={{ flex: 1 }}>{g.model} <span className="mono faint small">{g.id}</span></span><LevelBadge level={g.level} synthetic={g.synthetic} />
              </label>))}
          </div>
          <div><button className="btn primary" disabled={pick.length < 2 || f.name.length < 3 || create.busy} onClick={() => create.run()}><Boxes size={15} />Create cluster</button></div>
          <ErrorText error={create.error} />
        </div>
      </Card>
    </div>
  );
}


function PlanView() {
  const [lvl, setLvl] = useState<string>("");
  const { data } = useApi<{ gpus: number; units: PlanUnit[] }>(`/api/owner/plan${lvl ? `?min_level=${lvl}` : ""}`);
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><Network size={16} />How your GPUs group right now</span>}
      right={<select className="input" style={{ width: 200 }} value={lvl} onChange={e => setLvl(e.target.value)}>
        <option value="">Any verification level</option>{[2, 3, 4].map(l => <option key={l} value={l}>Only L{l}+ GPUs</option>)}</select>}>
      {!data ? <Skeleton /> : (
        <div className="stack" style={{ gap: 10 }}>
          <Callout tone="info">Whole clean nodes on one fabric become training clusters. Everything else that is healthy becomes a fleet for separate jobs, grouped by model and site. Failing, unscanned and rented GPUs are left out.</Callout>
          {data.units.length === 0 ? <Empty title="No usable GPUs" /> : data.units.map((u, i) => (
            <div key={i} className="issue row">
              <Badge tone={u.kind === "cluster" ? "info" : "neutral"}>{u.kind === "cluster" ? "training cluster" : "fleet"}</Badge>
              <div style={{ flex: 1 }}><b>{u.gpus} × {u.model}</b>
                <div className="small faint">{u.nodes} nodes{u.fabric ? ` · fabric ${u.fabric}` : ""} · {u.sites.join(", ")} · avg health {u.avg_score}</div></div>
              <div className="stack" style={{ gap: 2, alignItems: "flex-end" }}><span className="num">{fmtMoney(u.rate_per_hr, true)}/hr</span><span className="num small faint">{fmtMoney(u.price)} to sell</span></div>
            </div>))}
          <div className="small muted">To sell or rent with other owners, <Link to="/pools/new">start a pool</Link>.</div>
        </div>
      )}
    </Card>
  );
}

function LedgerView() {
  const { data } = useApi<{ total: number; entries: LedgerEntry[] }>("/api/owner/ledger");
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><CircleDollarSign size={16} />Earnings ledger (mock money)</span>}
      right={data && <b className="num">{fmtMoney(data.total, true)} total</b>} pad={false}>
      {!data ? <div className="card-b"><Skeleton /></div> : data.entries.length === 0 ? <Empty title="No earnings yet">Rentals add an entry when they end; sales when they complete.</Empty> : (
        <div className="table-wrap"><table className="tbl">
          <thead><tr><th>When</th><th>Kind</th><th>From</th><th>Note</th><th className="r">Amount</th></tr></thead>
          <tbody>{data.entries.map((e, i) => (
            <tr key={i}><td className="muted small">{fmtTime(e.time)}</td><td><span className="tag">{e.kind}</span></td>
              <td className="mono"><Link to={e.ref.startsWith("deal") ? `/deals/${e.ref}` : `/rentals/${e.ref}`}>{e.ref}</Link></td>
              <td className="muted small">{e.note}</td><td className="r num">{fmtMoney(e.amount, true)}</td></tr>))}</tbody>
        </table></div>
      )}
    </Card>
  );
}


const PROT_TONE = { protected: "good", capable_not_protected: "warn", not_capable: "info", unknown: "info", demo: "info" } as const;

export function ProtectionPanel({ p }: { p: Agent["protection"] }) {
  if (!p) return null;
  return (
    <div className="stack" style={{ gap: 8 }}>
      <Callout tone={PROT_TONE[p.state]}><b>{p.label}.</b> {p.detail}
        {p.state === "capable_not_protected" && " Your machine can reach level 4: turning protection on raises trust, and renters who require L4 can pick it."}
        {p.state === "unknown" && <> Run <code className="mono">python gpuproof_agent.py capabilities --server {location.origin}</code> on the machine, or keep <code className="mono">serve</code> running (it reports every 6 hours).</>}
      </Callout>
      {p.guide && <ol className="small" style={{ margin: "0 0 0 18px", padding: 0 }}>{p.guide.map((g, i) => <li key={i} style={{ marginBottom: 4 }}>{g}</li>)}</ol>}
      {p.guide && <div className="small faint">Setup script: <code className="mono">sudo bash scripts/protect.sh</code> (dry run, changes nothing) then <code className="mono">--apply</code>. Not yet tested on real confidential hardware; read each step.</div>}
    </div>
  );
}


export function ListingStatus({ checks }: { checks: ListingCheck[] }) {
  const list = checks.filter(c => c.needed_for === "list");
  const listed = list.every(c => c.ok);
  const rentable = listed && checks.every(c => c.ok);
  const done = checks.filter(c => c.ok).length;
  if (checks.some(c => c.test_machine)) {
    const verified = checks.filter(c => c.key !== "ownership" && c.key !== "access" && c.key !== "terms").every(c => c.ok);
    return (
      <div className="card-b" style={{ borderBottom: "1px solid var(--border)" }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <b>Test machine · not listed</b><span className="badge info">{verified ? "verification works" : "verification incomplete"}</span>
        </div>
        <div className="small muted" style={{ marginTop: 6 }}>Nobody can rent or buy it. Use it to try the agent, the health report, the challenge and alerts. To list a machine you own, enrol it as a new agent.</div>
      </div>
    );
  }
  return (
    <div className="card-b" style={{ borderBottom: "1px solid var(--border)" }}>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
        <b>{rentable ? "Listed for rent and sale" : listed ? "Listed for sale; not yet rentable" : "Not listed yet"}</b>
        <span className="small muted">{done} of {checks.length} steps done</span>
      </div>
      <div className="small muted" style={{ marginBottom: 10 }}>Only GPUs set up through GPUProof appear in the market. Finish each step below.</div>
      <ol className="steps-list">{checks.map(c => (
        <li key={c.key} className={c.ok ? "ok" : "todo"}>
          <span className="dot">{c.ok ? "✓" : ""}</span>
          <div><div><b>{c.label}</b>{c.needed_for === "rent" && <span className="faint"> · needed to rent</span>}</div><div className="small muted">{c.detail}</div></div>
        </li>))}</ol>
    </div>
  );
}


const OWN_OPTIONS = [
  ["own", "I own this machine", "I own this machine and its GPUs, and I am allowed to rent them out or sell them."],
  ["lease_allows", "I lease this physical hardware, and the contract allows renting it out", "I lease or finance this physical hardware (it is not a cloud server), and my contract allows me to rent it out to others."],
  ["test", "Test machine only", "This is a test machine. It must not be rented or sold. Use this for cloud servers (AWS, Google Cloud, Azure, RunPod, Vast.ai…), Colab, Kaggle, or any machine you do not own."],
] as const;

function OwnershipBox({ a, onChange }: { a: Agent; onChange: () => void }) {
  const cur = (a.meta.ownership as { basis?: string; time?: number } | undefined) ?? {};
  const hosted = a.platform?.block;
  const review = a.platform?.review;
  const [basis, setBasis] = useState<string>(cur.basis ?? (hosted ? "test" : ""));
  const [ok, setOk] = useState(false);
  const save = useAction(async () => { await api(`/api/owner/agents/${a.agent_id}/ownership`, { basis, confirm: ok }); onChange(); });
  const [edit, setEdit] = useState(!cur.basis);
  if (!edit) {
    const o = OWN_OPTIONS.find(x => x[0] === cur.basis);
    const rv = (a.meta.ownership as { review?: string; review_note?: string } | undefined)?.review;
    return <Callout tone={cur.basis === "test" ? "info" : rv === "rejected" || hosted ? "bad" : rv === "pending" ? "warn" : "good"}><b>{o?.[1]}.</b>{" "}
      {cur.basis === "test" ? "Verified, but not listed: nobody can rent or buy it."
        : hosted ? `But this machine is on ${hosted}, so it cannot be listed.`
        : rv === "pending" ? "Waiting for an admin to check it."
        : rv === "rejected" ? `An admin did not accept it: ${(a.meta.ownership as { review_note?: string }).review_note || "no note"}.`
        : "Statement recorded."}{" "}
      <button className="linkbtn" onClick={() => setEdit(true)}>Change</button></Callout>;
  }
  return (
    <div className="stack" style={{ gap: 8, marginBottom: 6 }}>
      <div className="section-title" style={{ margin: 0 }}>Can this machine be rented or sold?</div>
      {hosted && <Callout tone="warn">This machine is on <b>{hosted}</b>. It belongs to that provider, whose terms do not allow reselling it, so it can only be a test machine.</Callout>}
      {!hosted && review && <Callout tone="info">An admin will check your statement before this machine is listed, because {review}. That is fine for your own server in a rented rack.</Callout>}
      <div className="stack" style={{ gap: 6 }}>{OWN_OPTIONS.map(([k, label, text]) => (
        <label key={k} className="check" style={{ alignItems: "flex-start", opacity: hosted && k !== "test" ? 0.45 : 1 }}>
          <input type="radio" name={`own-${a.agent_id}`} checked={basis === k} disabled={!!hosted && k !== "test"} onChange={() => setBasis(k)} />
          <span><b>{label}</b><div className="small muted">{text}</div></span>
        </label>))}</div>
      {basis && basis !== "test" && <label className="check"><input type="checkbox" checked={ok} onChange={e => setOk(e.target.checked)} />
        <span className="small">I confirm the statement above is true. False statements break the GPUProof terms and can end my account.</span></label>}
      <div className="row"><button className="btn primary sm" disabled={!basis || (basis !== "test" && !ok) || save.busy} onClick={() => save.run()}>Save</button></div>
      <ErrorText error={save.error} />
    </div>
  );
}


interface NetInfo { enabled: boolean; configured: boolean; connected: boolean; tenant: string | null; connected_at: number | null; api_url: string | null;
  machines: { agent_id: string; label: string; ips: string[]; network_seen: number | null }[] }

/** Owners connect their network to FlowMind so the switches' / hosts' sFlow data can vouch for each machine. */
function NetworkConnect() {
  const { data, reload } = useApi<NetInfo>("/api/owner/network");
  const [key, setKey] = useState<{ edge_key: string; api_url: string } | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const connect = useAction(async () => { setKey(await api("/api/owner/network/connect", {})); reload(); });
  if (!data || !data.enabled) return null;
  const copy = (id: string, t: string) => { navigator.clipboard.writeText(t); setCopied(id); setTimeout(() => setCopied(null), 1500); };
  const api_ = key?.api_url ?? data.api_url ?? "<FlowMind API URL>";
  const hsflow = `sflow {\n  collector { ip=<your edge collector's address> udpport=6343 }\n  sampling = 64\n  polling = 10\n  pcap { dev = <your network interface, e.g. eth0> }\n}`;
  const edge = `git clone https://github.com/utkarshsharma19/SFlow-MCP-Server.git && cd SFlow-MCP-Server/deploy/edge\nFLOWMIND_API_URL=${api_} FLOWMIND_API_KEY=${key?.edge_key ?? "<your edge key>"} docker compose up -d`;
  const anySeen = data.machines.some(m => m.network_seen && Date.now() / 1000 - m.network_seen < 86400);
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><Network size={16} />Network witness (FlowMind)</span>}
      right={data.connected ? (anySeen ? <Badge tone="good">connected, traffic seen</Badge> : <Badge tone="warn">connected, no traffic yet</Badge>) : <Badge tone="warn">required to list</Badge>}>
      <div className="stack" style={{ gap: 12 }}>
        <div className="small muted">To be listed, a machine's traffic must be visible to FlowMind through sFlow, separately from the GPUProof agent. Renters see that the network carries their traffic; outages are measured from both sides. Switch-level sFlow is the strongest proof; host sFlow (hsflowd on the machine) is the minimum.</div>
        {!data.connected && !key && (
          <div className="row"><button className="btn primary" disabled={connect.busy || !data.configured} onClick={() => connect.run()}><Network size={14} />Connect network</button>
            {!data.configured && <span className="small faint">FlowMind is not configured on this server yet.</span>}</div>)}
        {key && <Callout tone="warn"><b>Your edge key (shown once):</b> <code className="mono" style={{ wordBreak: "break-all" }}>{key.edge_key}</code>{" "}
          <button className="btn sm" onClick={() => copy("k", key.edge_key)}>{copied === "k" ? "Copied" : "Copy"}</button></Callout>}
        {(data.connected || key) && (
          <ol className="small" style={{ margin: 0, paddingLeft: 20, lineHeight: 1.7 }}>
            <li><b>On a machine at your site</b> (any small Linux box with Docker), start the edge collector. It receives sFlow and sends summaries to FlowMind over HTTPS; nothing is opened to the internet.
              <pre className="code-block">{edge}<button className="btn sm copy" onClick={() => copy("e", edge)}>{copied === "e" ? "Copied" : "Copy"}</button></pre></li>
            <li><b>On each GPU machine</b>, install <a href="https://sflow.net/host-sflow-linux-config.php" target="_blank" rel="noopener noreferrer">hsflowd</a> and point it at the edge collector (<span className="mono">/etc/hsflowd.conf</span>), or turn on sFlow on your switch with the same collector address.
              <pre className="code-block">{hsflow}<button className="btn sm copy" onClick={() => copy("h", hsflow)}>{copied === "h" ? "Copied" : "Copy"}</button></pre></li>
            <li>Within a few minutes each machine below shows "seen".{data.connected && !key && <> Lost the key? <button className="linkbtn" onClick={() => connect.run()}>Issue a new one</button> (the old one stops working).</>}</li>
          </ol>)}
        {data.machines.length > 0 && (
          <div className="table-wrap"><table className="tbl small">
            <thead><tr><th>Machine</th><th>Addresses</th><th>Seen on the network</th></tr></thead>
            <tbody>{data.machines.map(m => (
              <tr key={m.agent_id}><td>{m.label}</td><td className="mono">{m.ips.join(", ") || "–"}</td>
                <td>{m.network_seen ? <Badge tone={Date.now() / 1000 - m.network_seen < 86400 ? "good" : "warn"}>{fmtTime(m.network_seen)}</Badge> : <span className="faint">not yet</span>}</td></tr>))}</tbody>
          </table></div>)}
        <ErrorText error={connect.error} />
      </div>
    </Card>
  );
}
