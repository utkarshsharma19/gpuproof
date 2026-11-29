import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Boxes, Gauge, Network, ShoppingCart, Timer, TriangleAlert } from "lucide-react";
import { api, fmtMoney, type ClusterDetail, type ClusterSummary, type Deal, type RentalFull } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Battery, Callout, Card, Empty, ErrorText, Skeleton, Stat, VerdictBadge } from "../components/ui";
import { Readiness } from "../components/Readiness";

export function ClusterList() {
  const { data, error } = useApi<ClusterSummary[]>("/api/clusters");
  return (
    <Page title="GPU clusters" sub="Whole nodes and their network, checked together. A cluster is only as good as its weakest card and link.">
      <ErrorText error={error} />
      {!data ? <Skeleton rows={6} /> : (
        <div className="grid g3">
          {data.map(c => (
            <Link key={c.id} to={`/clusters/${c.id}`} className="card" style={{ textDecoration: "none", color: "inherit", display: "block" }}>
              <div className="card-b stack" style={{ gap: 12 }}>
                <div className="row" style={{ alignItems: "flex-start" }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontWeight: 650 }}>{c.name}</div>
                    <div className="faint small mono">{c.id} · {c.region} · {c.owner} {c.synthetic && "· synthetic"}</div>
                  </div>
                  <VerdictBadge v={c.verdict} />
                </div>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <Battery score={c.score} />
                  <span className="small muted">{c.nodes} nodes · {c.gpus} GPUs</span>
                </div>
                <div className="tiles" style={{ gridTemplateColumns: "repeat(3, 1fr)" }}>
                  <div className="tile"><div className="k">Usable for training</div><div className="v">{c.usable_gpus}</div></div>
                  <div className="tile"><div className="k">Fabric speed</div><div className={`v ${c.fabric_ratio < 0.85 ? "down" : ""}`}>{Math.round(c.fabric_ratio * 100)}%</div></div>
                  <div className="tile"><div className="k">Failing</div><div className={`v ${c.counts.failing ? "down" : ""}`}>{c.counts.failing}</div></div>
                </div>
                <div className="row small" style={{ justifyContent: "space-between" }}>
                  <span className="muted">{c.listing.for_rent && c.rent_per_gpu_hr != null ? `${fmtMoney(c.rent_per_gpu_hr, true)}/GPU-hr` : "not for rent"}</span>
                  <span className="muted">{c.listing.for_sale ? `${fmtMoney(c.buy_all_available.total)} for ${c.buy_all_available.gpus}` : "not for sale"}</span>
                </div>
                <div className="small faint">{c.fabric}{c.training_at_scale ? " · ready for multi-node training" : ""}</div>
              </div>
            </Link>
          ))}
        </div>
      )}
    </Page>
  );
}

export function ClusterPage() {
  const { id = "" } = useParams();
  const { user } = useAuth();
  const nav = useNavigate();
  const { data: c, error } = useApi<ClusterDetail>(`/api/clusters/${encodeURIComponent(id)}`);
  const [count, setCount] = useState(8);
  const [hours, setHours] = useState(24);
  const [sel, setSel] = useState<"available" | "healthy" | "count">("healthy");
  const [offer, setOffer] = useState<string>("");
  const rent = useAction(async () => { const r = await api<RentalFull>(`/api/clusters/${id}/rent`, { hours, count }); nav(`/rentals/${r.id}`); });
  const buy = useAction(async () => {
    const d = await api<Deal>("/api/deals", { cluster_id: id, selection: sel, count, offer: offer ? Number(offer) : undefined });
    nav(`/deals/${d.id}`);
  });
  if (error) return <Page title="Cluster"><ErrorText error={error} /></Page>;
  if (!c) return <Page title="Cluster"><Skeleton rows={8} /></Page>;
  const r = c.report;
  const rows = Object.fromEntries(r.gpu_rows.map(g => [g.id, g]));
  const canAct = user?.role === "renter" || (user?.role === "owner" && user.owner_ref !== c.owner);
  return (
    <Page title={c.name} sub={<>{c.id} · {c.region} · owner {c.owner} · {c.synthetic ? "synthetic demo cluster" : "real telemetry"}</>}
      actions={<VerdictBadge v={r.verdict} />}>
      <div className="grid g4">
        <Stat label="Cluster health" value={<Battery score={r.score} />} hint="Weighted to the weakest 10% of cards and the fabric" icon={<Gauge size={14} />} />
        <Stat label="GPUs" value={`${r.counts.healthy}/${r.gpus} healthy`} hint={`${r.counts.watch} watch · ${r.counts.risky} risky · ${r.counts.failing} failing`} icon={<Boxes size={14} />} />
        <Stat label="All-reduce bandwidth" value={`${c.fabric.measured_busbw_gbps} GB/s`} hint={`${Math.round(r.fabric_ratio * 100)}% of ${c.fabric.expected_busbw_gbps} GB/s expected · ${c.fabric.kind}`} icon={<Network size={14} />} />
        <Stat label="Clean for training" value={`${r.usable_gpus} GPUs`} hint={r.usable_nodes.length ? `nodes ${r.usable_nodes.join(", ")}` : "no fully clean node"} icon={<Timer size={14} />} />
      </div>
      <Callout tone={r.verdict === "healthy" ? "good" : r.verdict === "watch" ? "warn" : "bad"}>{r.summary.replace(/^\[MOCK\]\s*/, "")}</Callout>

      <div className="grid g2">
        <Card title="Findings">
          {r.findings.length === 0 ? <div className="muted small">No problems found.</div> :
            <div className="stack" style={{ gap: 8 }}>{r.findings.map((f, i) => (
              <div key={i} className="issue row" style={{ alignItems: "flex-start" }}>
                <TriangleAlert size={15} color={f.severity === "risky" ? "var(--serious)" : "var(--warn)"} style={{ marginTop: 3 }} />
                <div style={{ flex: 1 }}>{f.text}{f.ref && <div className="evidence"><span>✓ {f.ref} = {f.value}</span></div>}</div>
              </div>))}</div>}
          {r.weakest_gpu && <div className="small muted" style={{ marginTop: 12 }}>Weakest card: <Link to={`/?gpu=${r.weakest_gpu.id}`} className="mono">{r.weakest_gpu.id}</Link> at {r.weakest_gpu.score}%.</div>}
        </Card>
        <Card title="Rent or buy">
          {!user ? <Callout tone="info"><Link to={`/login?next=/clusters`}>Log in</Link> to rent or make an offer.</Callout>
            : !canAct ? <Callout tone="info">{user.owner_ref === c.owner ? "This is your cluster." : "Use a renter or buyer account."}</Callout> : (
            <div className="stack" style={{ gap: 16 }}>
              {c.listing.for_rent && user.role === "renter" && (
                <div className="stack">
                  <div className="section-title" style={{ margin: 0 }}><Timer size={13} />Rent GPUs from this cluster</div>
                  <div className="row">
                    <input className="input num" style={{ width: 90 }} type="number" min={1} max={c.available} value={count} onChange={e => setCount(+e.target.value || 1)} aria-label="GPUs" /> GPUs for
                    <input className="input num" style={{ width: 90 }} type="number" min={1} value={hours} onChange={e => setHours(+e.target.value || 1)} aria-label="Hours" /> hours
                  </div>
                  <div className="small muted">About {fmtMoney((c.rent_per_gpu_hr ?? 0) * count * hours)} total. We pick whole clean nodes first and never give you a failing card.</div>
                  <div><button className="btn primary" disabled={rent.busy} onClick={() => rent.run()}><Timer size={15} />Rent {count} GPUs</button></div>
                  <ErrorText error={rent.error} />
                </div>
              )}
              {c.listing.for_sale && (
                <div className="stack">
                  <div className="section-title" style={{ margin: 0 }}><ShoppingCart size={13} />Make an offer</div>
                  <div className="seg" style={{ alignSelf: "flex-start" }}>
                    {([["healthy", "Healthy cards only"], ["available", "Everything available"], ["count", "Best N cards"]] as const).map(([k, l]) =>
                      <button key={k} className={sel === k ? "on" : ""} onClick={() => setSel(k)}>{l}</button>)}
                  </div>
                  {sel === "count" && <div className="row"><input className="input num" style={{ width: 90 }} type="number" min={1} value={count} onChange={e => setCount(+e.target.value || 1)} /> GPUs</div>}
                  <div className="row"><span className="small muted">Your offer (USD, blank = asking price)</span>
                    <input className="input num" style={{ width: 160 }} type="number" min={1} value={offer} onChange={e => setOffer(e.target.value)} placeholder={String(c.buy_all_available.total)} /></div>
                  <div className="small muted">Next: seller accepts or counters → automatic inspection snapshot → escrow → shipping → delivery check against the snapshot.</div>
                  <div><button className="btn" disabled={buy.busy} onClick={() => buy.run()}><ShoppingCart size={15} />Send offer</button></div>
                  <ErrorText error={buy.error} />
                </div>
              )}
            </div>
          )}
        </Card>
      </div>

      <Readiness target={{ kind: "cluster", id: c.id, intent: "rent", count: Math.min(8, c.available || 8) }} title="Check before you rent or buy" />
      <Card title={`Nodes · ${r.nodes}`}>
        <div className="node-grid">
          {r.node_rows.map(n => (
            <div key={n.id} className={`node ${n.usable_for_training ? "" : "bad"}`}>
              <div className="row"><b>{n.id}</b><VerdictBadge v={n.fabric.verdict as never} />
                <span className="spacer" /><span className="small muted">{n.usable_for_training ? "clean" : "excluded"}</span></div>
              <div className="small muted" style={{ marginTop: 4 }}>{n.fabric.findings[0]?.text ?? "Link healthy"}</div>
              <div className="gpu-cells">
                {c.nodes.find(x => x.id === n.id)!.gpus.map(gid => {
                  const g = rows[gid];
                  return (
                    <Link key={gid} to={`/?gpu=${gid}`} className={`gpu-cell ${g.status}`} title={`${gid} · ${g.verdict ?? "no report"} · ${g.status}`} style={{ textDecoration: "none", color: "inherit" }}>
                      <div className="mini-bar"><i style={{ width: `${g.score ?? 0}%`, background: (g.score ?? 0) >= 75 ? "var(--good)" : (g.score ?? 0) >= 50 ? "var(--warn)" : (g.score ?? 0) >= 30 ? "var(--serious)" : "var(--bad)" }} /></div>
                      <div className="num" style={{ fontWeight: 600, marginTop: 4 }}>{g.score ?? "–"}%</div>
                      <div className="faint">{gid.split("-").pop()}{g.status !== "available" ? ` · ${g.status}` : ""}</div>
                    </Link>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
        {r.unscanned > 0 && <Empty title={`${r.unscanned} GPUs have no report yet`} />}
      </Card>
    </Page>
  );
}
