import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Flag, ShieldCheck, ShoppingCart, Timer, X } from "lucide-react";
import { api, fmtMoney, fmtPct, type PriceSource, type Deal, type GpuDetail, type ListingRow, type Meta, type RentalFull } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Battery, CheckList, Callout, Empty, ErrorText, LevelBadge, Skeleton, VerdictBadge } from "../components/ui";
import { LineChart, Sparkline } from "../components/charts";
import { HealthReport, TelemetryTable } from "../components/HealthReport";
import { EvidenceCheck } from "../components/EvidenceCheck";

type Mode = "rent" | "buy";
const COLS: [string | null, string, string][] = [
  ["id", "GPU", ""], ["model", "Model", ""], ["verdict", "Health", ""], ["health", "Battery", ""], [null, "Data", ""],
  ["last", "Last", "r"], ["change", "30d", "r"], ["high", "30d high", "r"], ["low", "30d low", "r"],
  [null, "Trend", ""], ["region", "Region", ""], ["age", "Age", "r"],
];

export default function Market() {
  const [mode, setMode] = useState<Mode>("rent");
  const [sort, setSort] = useState({ key: "health", dir: "desc" });
  const [filters, setFilters] = useState({ verdict: "", fit_for: "", model: "", scope: "verified" as "verified" | "demo" });
  const [rows, setRows] = useState<ListingRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [params, setParams] = useSearchParams();
  const selected = params.get("gpu");
  const setSelected = (id: string | null) => setParams(id ? { gpu: id } : {}, { replace: true });
  const meta = useApi<Meta>("/api/meta");

  const load = async (offset = 0) => {
    setLoading(true);
    const q = new URLSearchParams({ mode, sort: sort.key, dir: sort.dir, limit: "100", offset: String(offset),
      verdict: filters.verdict, fit_for: filters.fit_for, model: filters.model, scope: filters.scope });
    const j = await api<{ rows: ListingRow[]; total: number }>(`/api/listings?${q}`);
    setRows(r => (offset ? r.concat(j.rows) : j.rows)); setTotal(j.total); setLoading(false);
  };
  useEffect(() => { load(); }, [mode, sort, filters]); // eslint-disable-line react-hooks/exhaustive-deps

  const clickSort = (k: string | null) => {
    if (!k) return;
    setSort(s => s.key === k ? { key: k, dir: s.dir === "desc" ? "asc" : "desc" } : { key: k, dir: ["id", "model", "region"].includes(k) ? "asc" : "desc" });
  };
  const f = (k: keyof typeof filters, v: string | boolean) => setFilters(x => ({ ...x, [k]: v }));

  return (
    <Page title="GPU market" sub="Every listing has an AI health report. Every number in it is checked against the raw telemetry."
      actions={<div className="seg">{(["rent", "buy"] as Mode[]).map(m => <button key={m} className={mode === m ? "on" : ""} onClick={() => setMode(m)}>{m === "rent" ? "Rent $/hr" : "Buy $"}</button>)}</div>}>
      <MarketRates scope={filters.scope} onPick={m => f("model", m)} />
      <div className="card">
        <div className="card-h" style={{ flexWrap: "wrap" }}>
          <select className="input" style={{ width: 180 }} value={filters.verdict} onChange={e => f("verdict", e.target.value)} aria-label="Health">
            <option value="">All health</option><option value="healthy">Healthy only</option>
            <option value="healthy,watch">Healthy or watch</option><option value="risky,failing">Risky or failing</option>
          </select>
          <select className="input" style={{ width: 180 }} value={filters.fit_for} onChange={e => f("fit_for", e.target.value)} aria-label="Use">
            <option value="">Any use</option><option value="training">Good for training</option>
            <option value="inference">Good for inference</option><option value="dev">Good for dev</option>
          </select>
          <select className="input" style={{ width: 200 }} value={filters.model} onChange={e => f("model", e.target.value)} aria-label="Model">
            <option value="">All models</option>{meta.data?.models.map(m => <option key={m}>{m}</option>)}
          </select>
          <div className="seg" role="tablist" aria-label="Which listings">
            <button className={filters.scope === "verified" ? "on" : ""} onClick={() => f("scope", "verified")}>Verified GPUs</button>
            <button className={filters.scope === "demo" ? "on" : ""} onClick={() => f("scope", "demo")}>Demo listings (synthetic)</button>
          </div>
          <span className="right faint small">{rows.length} of {total.toLocaleString()} GPUs</span>
        </div>
        <div className="table-wrap" style={{ maxHeight: "calc(100vh - 250px)" }}>
          <table className="tbl">
            <thead><tr>{COLS.map(([k, label, c]) => (
              <th key={label} className={`${c} ${k ? "sortable" : ""} ${k === sort.key ? "sorted" : ""}`} onClick={() => clickSort(k)}>
                {label}{k === sort.key ? (sort.dir === "desc" ? " ↓" : " ↑") : ""}
              </th>))}</tr></thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.id} className={`clickable ${r.id === selected ? "selected" : ""}`} onClick={() => setSelected(r.id)}>
                  <td className="mono">{r.id} {!r.synthetic && <span className="tag real">real</span>}</td>
                  <td>{r.model}</td>
                  <td><VerdictBadge v={r.verdict} />{r.second_opinion_disagrees && <Flag size={13} style={{ color: "var(--warn)", marginLeft: 6, verticalAlign: -2 }} aria-label="Second opinion disagrees" />}</td>
                  <td><Battery score={r.score} /></td>
                  <td><LevelBadge level={r.level} synthetic={r.synthetic} /></td>
                  <td className="r num">{fmtMoney(r.price.last, mode === "rent")}</td>
                  <td className={`r num ${r.price.change_pct > 0 ? "up" : r.price.change_pct < 0 ? "down" : ""}`}>{fmtPct(r.price.change_pct)}</td>
                  <td className="r num muted">{fmtMoney(r.price.high, mode === "rent")}</td>
                  <td className="r num muted">{fmtMoney(r.price.low, mode === "rent")}</td>
                  <td><Sparkline values={r.spark} /></td>
                  <td className="muted">{r.region}</td>
                  <td className="r num muted">{r.age_months} mo</td>
                </tr>
              ))}
            </tbody>
          </table>
          {loading && rows.length === 0 && <div className="card-b"><Skeleton rows={6} /></div>}
          {!loading && rows.length === 0 && (filters.scope === "verified"
            ? <div className="market-empty">
                <div className="lp-ico" style={{ margin: "0 auto" }}><ShieldCheck size={18} /></div>
                <b>No verified GPUs {filters.verdict || filters.model || filters.fit_for ? "match these filters" : "are listed yet"}</b>
                <div className="small muted" style={{ maxWidth: 520 }}>A GPU is listed only after its owner installs the GPUProof agent, its signed data passes every check, it has a health report, and the owner confirms they own it.</div>
                <div className="row" style={{ justifyContent: "center", flexWrap: "wrap" }}>
                  <button className="btn primary" onClick={() => f("scope", "demo")}>See demo listings</button>
                  <Link className="btn" to="/login?mode=signup&role=owner&next=/owner">List your GPU</Link>
                </div>
              </div>
            : <Empty title="No GPUs match these filters" />)}
        </div>
        {rows.length < total && <div className="card-b" style={{ textAlign: "center" }}><button className="btn" onClick={() => load(rows.length)}>Show more</button></div>}
      </div>
      {selected && <GpuDrawer id={selected} mode={mode} onClose={() => setSelected(null)} />}
    </Page>
  );
}

function GpuDrawer({ id, mode, onClose }: { id: string; mode: Mode; onClose: () => void }) {
  const { user } = useAuth();
  const nav = useNavigate();
  const { data: g, error } = useApi<GpuDetail>(`/api/gpus/${encodeURIComponent(id)}`);
  const [hours, setHours] = useState(24);
  const [offer, setOffer] = useState("");
  const rent = useAction(async () => { const r = await api<RentalFull>(`/api/gpus/${encodeURIComponent(id)}/rent`, { hours }); nav(`/rentals/${r.id}`); });
  const buy = useAction(async () => { const d = await api<Deal>("/api/deals", { gpu_id: id, offer: offer ? Number(offer) : undefined }); nav(`/deals/${d.id}`); });
  useEffect(() => { const k = (e: KeyboardEvent) => e.key === "Escape" && onClose(); addEventListener("keydown", k); return () => removeEventListener("keydown", k); }, [onClose]);

  const s = g?.stats[mode];
  const isRent = mode === "rent";
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label="GPU details">
        <div className="drawer-h">
          <div className="row" style={{ alignItems: "flex-start" }}>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 19, fontWeight: 650 }}>{g?.model ?? "Loading…"}</div>
              {g && <div className="small muted">{g.id} · {g.listing.region} · {g.age_months} months · {g.power_on_hours.toLocaleString()} hours on · {g.listing.owner} · {g.synthetic ? "synthetic" : "real telemetry"}</div>}
            </div>
            <button className="btn ghost sm" style={{ marginLeft: "auto" }} onClick={onClose} aria-label="Close"><X size={16} /></button>
          </div>
          {g && s && (
            <div className="row" style={{ marginTop: 12, alignItems: "baseline", gap: 14 }}>
              <span className="num" style={{ fontSize: 30, fontWeight: 650, letterSpacing: "-0.02em" }}>{fmtMoney(s.last, isRent)}{isRent && <span className="muted" style={{ fontSize: 14 }}>/hr</span>}</span>
              <span className={`num ${s.change_pct >= 0 ? "up" : "down"}`}>{fmtPct(s.change_pct)} · 30d</span>
              <VerdictBadge v={g.report?.verdict} />
            </div>
          )}
        </div>
        <ErrorText error={error} />
        {!g ? <div className="drawer-s"><Skeleton rows={8} /></div> : (
          <>
            <div className="drawer-s"><div className="section-title">Health report</div><HealthReport report={g.report} gpu={g} /></div>
            {user && <div className="drawer-s"><div className="section-title">Check a seller's document</div><EvidenceCheck gid={g.id} /></div>}
            <div className="drawer-s">
              <div className="section-title">{isRent ? "Rent" : "Buy"} · test mode</div>
              {!user ? <Callout tone="info"><Link to={`/login?next=/`}>Log in</Link> to {isRent ? "rent" : "make an offer on"} this GPU.</Callout>
                : user.owner_ref === g.listing.owner ? <Callout tone="info">This is your GPU. Manage it under <Link to="/owner">My GPUs</Link>.</Callout>
                : isRent ? (user.role !== "renter" ? <Callout tone="info">Renting needs a renter account.</Callout> : (
                  <div className="stack">
                    <div className="row">
                      <input className="input num" type="number" min={1} max={2160} value={hours} onChange={e => setHours(+e.target.value || 1)} style={{ width: 100 }} aria-label="Hours" />
                      <span className="muted">hours · {fmtMoney((s?.last ?? 0) * hours, true)} total</span>
                      <button className="btn primary" disabled={rent.busy} onClick={() => rent.run()}><Timer size={15} />Rent this GPU</button>
                    </div>
                    <div className="small muted">Next: both sides sign the auto-drafted SLA, then you get SSH and Jupyter access, set your network rules and can test them.</div>
                    <ErrorText error={rent.error} />
                  </div>
                )) : (
                  <div className="stack">
                    <div className="row"><span className="small muted">Your offer (USD, blank = asking {fmtMoney(s?.last)})</span>
                      <input className="input num" style={{ width: 140 }} type="number" min={1} value={offer} onChange={e => setOffer(e.target.value)} /></div>
                    <div className="row"><button className="btn primary" disabled={buy.busy} onClick={() => buy.run()}><ShoppingCart size={15} />Send offer</button></div>
                    <div className="small muted">Next: seller accepts or counters → automatic inspection snapshot → escrow → shipping → delivery check.</div>
                    <ErrorText error={buy.error} />
                  </div>
                )}
            </div>
            {g.verification && (
              <div className="drawer-s">
                <div className="section-title">Telemetry verification · <LevelBadge level={g.verification.level} /></div>
                <div className="small muted" style={{ marginBottom: 10 }}>{g.verification.text} {g.verification.batches} signed batches from agent <span className="mono">{g.verification.agent_id}</span>.</div>
                <CheckList checks={g.verification.checks} />
              </div>
            )}
            <div className="drawer-s">
              <div className="section-title">Listing SLA</div>
              <div className="row" style={{ marginBottom: 10 }}>
                {g.report?.sla.in_warranty !== undefined && <span className={`badge ${g.report.sla.in_warranty ? "good" : "serious"}`}>{g.report.sla.in_warranty ? "in warranty" : "out of warranty"}</span>}
                <span className="small muted">{g.age_months} months old · warranty {g.report?.sla.warranty_months ?? "?"} months (checked in code)</span>
              </div>
              <div className="callout">{g.sla_text}</div>
            </div>
            {g.market && <div className="drawer-s"><RealRate g={g} ask={s?.last ?? g.listing.rent_per_hr} /></div>}
            <div className="drawer-s">
              <div className="section-title">Simulated price · 30 days</div>
              <LineChart series={[{ name: "Price", values: g.series[mode] }]} fmt={v => fmtMoney(v, isRent)} height={200}
                xLabel={i => i === 29 ? "Today" : `${29 - i} days ago`} ariaLabel="Simulated 30-day price"
                refLines={[{ value: s!.high, label: "30d high" }, { value: s!.low, label: "30d low" }]} />
              <div className="tiles num" style={{ marginTop: 10 }}>
                <div className="tile"><div className="k">Open</div><div className="v">{fmtMoney(s!.open, isRent)}</div></div>
                <div className="tile"><div className="k">High</div><div className="v">{fmtMoney(s!.high, isRent)}</div></div>
                <div className="tile"><div className="k">Low</div><div className="v">{fmtMoney(s!.low, isRent)}</div></div>
                <div className="tile"><div className="k">Health</div><div className="v">{g.report ? `${g.report.score}%` : "–"}</div></div>
              </div>
            </div>
            <div className="drawer-s"><TelemetryTable gpu={g} /></div>
          </>
        )}
      </aside>
    </>
  );
}


export function Credit({ src }: { src: PriceSource }) {
  return <div className="small faint">Source: <a href={src.url} target="_blank" rel="noopener noreferrer">{src.text.split(",")[0]}</a>, GPU rental price history,{" "}
    <a href={src.license} target="_blank" rel="noopener noreferrer">CC BY 4.0</a>. {src.note}</div>;
}

interface RateRow { model: string; as_of: string; median: number; min: number; max: number; providers: number; spot: number | null;
  change_12w_pct: number | null; series: number[]; listed_median: number | null; listings: number }

function MarketRates({ scope, onPick }: { scope: string; onPick: (m: string) => void }) {
  const { data } = useApi<{ rows: RateRow[]; source: PriceSource }>(`/api/market/prices?scope=${scope}`);
  if (!data || !data.rows.length) return null;
  return (
    <div className="card">
      <div className="card-h"><b>Real cloud rental rates</b><span className="badge good">real data</span>
        <span className="small muted" style={{ marginLeft: "auto" }}>Week of {data.rows[0].as_of} · on-demand median per GPU-hour</span></div>
      <div className="rates">
        {data.rows.map(r => {
          const diff = r.listed_median ? (r.listed_median / r.median - 1) * 100 : null;
          return (
            <button key={r.model} className="rate" onClick={() => onPick(r.model)} title={`Show ${r.model} listings`}>
              <div className="small muted">{r.model}</div>
              <div className="row" style={{ alignItems: "baseline", gap: 8 }}>
                <span className="num" style={{ fontSize: 18, fontWeight: 650 }}>{fmtMoney(r.median, true)}</span>
                {r.change_12w_pct !== null && <span className={`num small ${r.change_12w_pct >= 0 ? "up" : "down"}`}>{fmtPct(r.change_12w_pct)} 12w</span>}
              </div>
              <Sparkline values={r.series} w={120} h={22} />
              <div className="small faint">{r.providers} providers{r.spot ? ` · spot ${fmtMoney(r.spot, true)}` : ""}</div>
              {diff !== null && <div className="small">Here: {fmtMoney(r.listed_median!, true)} <span className={diff <= 0 ? "down" : "up"}>({diff > 0 ? "+" : ""}{diff.toFixed(0)}%)</span></div>}
            </button>);
        })}
      </div>
      <div className="card-b" style={{ paddingTop: 0 }}><Credit src={data.source} /></div>
    </div>
  );
}

function RealRate({ g, ask }: { g: GpuDetail; ask: number }) {
  const m = g.market!;
  const diff = (ask / m.on_demand.median - 1) * 100;
  return (<>
    <div className="section-title">Real market rate · {m.slug.replace("nvidia-", "").toUpperCase()} <span className="badge good">real data</span></div>
    <div className="small" style={{ marginBottom: 10 }}>
      This listing asks <b className="num">{fmtMoney(ask, true)}/hr</b>, which is <b className={diff <= 0 ? "down" : "up"}>{Math.abs(diff).toFixed(0)}% {diff <= 0 ? "below" : "above"}</b> the
      cloud on-demand median of <b className="num">{fmtMoney(m.on_demand.median, true)}</b> ({m.on_demand.providers} providers, week of {m.as_of}).
      {m.spot && <> Spot median: <span className="num">{fmtMoney(m.spot.median, true)}</span>.</>}
    </div>
    <LineChart series={[{ name: "On-demand median", values: m.series.map(p => p.median) }, ...(m.spot_series.length === m.series.length ? [{ name: "Spot median", values: m.spot_series.map(p => p.median) }] : [])]}
      fmt={v => fmtMoney(v, true)} height={180} xLabel={i => m.series[i]?.date ?? ""} ariaLabel="Real weekly cloud rental price"
      refLines={[{ value: ask, label: "This listing" }]} />
    <div style={{ marginTop: 8 }}><Credit src={m.source} /></div>
  </>);
}
