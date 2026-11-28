import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { CheckCircle2, Handshake, Network, PenLine, Plus, ShoppingCart, Timer, Users } from "lucide-react";
import { api, fmtMoney, fmtTime, type Deal, type OwnerGpu, type Pool, type PoolTerms, type RentalFull } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Badge, Callout, Card, Empty, ErrorText, LevelBadge, Skeleton, Stat, StatusBadge } from "../components/ui";
import { Readiness } from "../components/Readiness";

export function PoolList() {
  const { user } = useAuth();
  const { data } = useApi<Pool[]>("/api/pools");
  return (
    <Page title="Pools" sub="GPUs from several owners, rented or sold as one. Each owner keeps their GPUs; one signed agreement covers the group."
      actions={user?.owner_ref && <Link to="/pools/new" className="btn primary" style={{ textDecoration: "none" }}><Plus size={15} />Start a pool</Link>}>
      {!data ? <Skeleton rows={5} /> : data.length === 0 ? <Card><Empty icon={<Users size={26} />} title="No pools yet">Owners start a pool and invite other owners.</Empty></Card> : (
        <div className="grid g3">{data.map(p => (
          <Link key={p.id} to={`/pools/${p.id}`} className="card" style={{ textDecoration: "none", color: "inherit", display: "block" }}>
            <div className="card-b stack" style={{ gap: 10 }}>
              <div className="row"><b style={{ flex: 1 }}>{p.name}</b><StatusBadge s={p.status === "active" ? "active" : "draft"} /></div>
              <div className="small muted">{p.members.length} owners · {p.gpus} GPUs · {p.free} free</div>
              <div className="row" style={{ gap: 6 }}>
                <Badge tone={p.kind === "cluster" ? "info" : "neutral"}>{p.kind === "cluster" ? "training cluster" : "fleet"}</Badge>
                {p.listing.for_rent && <span className="tag">rent</span>}{p.listing.for_sale && <span className="tag">sale</span>}
                {p.models.map(m => <span key={m} className="tag">{m}</span>)}
              </div>
              <div className="small faint">manager {p.manager}{p.rate_per_gpu_hr ? ` · ${fmtMoney(p.rate_per_gpu_hr, true)}/GPU-hr` : ""}</div>
            </div>
          </Link>))}</div>
      )}
    </Page>
  );
}

const DEFAULT_TERMS: PoolTerms = { split: "by_gpu_rate", manager_fee_pct: 5, exit_notice_days: 14, min_level_to_join: 1,
  breach_policy: "SLA credits are charged to the member whose GPU caused the breach.",
  sale_rule: "Every member whose GPUs are in a sale must accept the price.", governing_law: "State of Delaware, USA",
  dispute_resolution: "Good-faith talks for 14 days, then binding arbitration." };

export function PoolNew() {
  const nav = useNavigate();
  const mine = useApi<{ gpus: OwnerGpu[] }>("/api/owner/gpus");
  const [f, setF] = useState({ name: "", invite: "", for_rent: true, for_sale: false });
  const [terms, setTerms] = useState(DEFAULT_TERMS);
  const [pick, setPick] = useState<string[]>([]);
  const create = useAction(async () => {
    const p = await api<Pool>("/api/pools", { name: f.name, terms, gpu_ids: pick, for_rent: f.for_rent, for_sale: f.for_sale,
      invite: f.invite.split(",").map(s => s.trim()).filter(Boolean) });
    nav(`/pools/${p.id}`);
  });
  const free = (mine.data?.gpus ?? []).filter(g => !g.busy && g.verdict && g.verdict !== "failing");
  return (
    <Page title="Start a pool" sub="You become the manager. Invited owners add their own GPUs, then everyone signs.">
      <div className="grid g2">
        <Card title="Pool and agreement">
          <div className="stack" style={{ gap: 12 }}>
            <label className="field"><span>Name</span><input className="input" value={f.name} onChange={e => setF({ ...f, name: e.target.value })} placeholder="e.g. Austin + Dallas H100 pool" /></label>
            <label className="field"><span>Invite owners (usernames, comma separated)</span><input className="input" value={f.invite} onChange={e => setF({ ...f, invite: e.target.value })} placeholder="friend-owner, partner-co" /></label>
            <div className="grid g3">
              <label className="field"><span>Manager fee %</span><input className="input num" type="number" min={0} max={20} value={terms.manager_fee_pct} onChange={e => setTerms({ ...terms, manager_fee_pct: +e.target.value })} /></label>
              <label className="field"><span>Exit notice (days)</span><input className="input num" type="number" min={0} value={terms.exit_notice_days} onChange={e => setTerms({ ...terms, exit_notice_days: +e.target.value })} /></label>
              <label className="field"><span>Min level to join</span><select className="input" value={terms.min_level_to_join} onChange={e => setTerms({ ...terms, min_level_to_join: +e.target.value })}>{[0, 1, 2, 3, 4].map(l => <option key={l} value={l}>L{l}</option>)}</select></label>
            </div>
            <label className="field"><span>Governing law</span><input className="input" value={terms.governing_law} onChange={e => setTerms({ ...terms, governing_law: e.target.value })} /></label>
            <div className="row"><label className="check"><input type="checkbox" checked={f.for_rent} onChange={e => setF({ ...f, for_rent: e.target.checked })} />Offer for rent</label>
              <label className="check"><input type="checkbox" checked={f.for_sale} onChange={e => setF({ ...f, for_sale: e.target.checked })} />Offer for sale</label></div>
            <Callout tone="info">Revenue splits by each GPU's own rate. SLA credits are charged to whoever's GPU broke the terms. Every seller in a sale must accept the price.</Callout>
          </div>
        </Card>
        <Card title={`Your GPUs to contribute · ${pick.length} selected`} pad={false}>
          <div style={{ maxHeight: 460, overflowY: "auto" }}>{free.map(g => (
            <label key={g.id} className="list-item" style={{ cursor: "pointer" }}>
              <input type="checkbox" checked={pick.includes(g.id)} onChange={e => setPick(p => e.target.checked ? [...p, g.id] : p.filter(x => x !== g.id))} />
              <span style={{ flex: 1 }}>{g.model} <span className="mono faint small">{g.id}</span></span><LevelBadge level={g.level} synthetic={g.synthetic} />
            </label>))}</div>
        </Card>
      </div>
      <div className="row"><button className="btn primary" disabled={f.name.length < 3 || create.busy} onClick={() => create.run()}><Users size={15} />Create pool</button><ErrorText error={create.error} /></div>
    </Page>
  );
}

export function PoolPage() {
  const { id = "" } = useParams();
  const { user } = useAuth();
  const nav = useNavigate();
  const { data: p, set } = useApi<Pool>(`/api/pools/${id}`);
  const mine = useApi<{ gpus: OwnerGpu[] }>(user?.owner_ref ? "/api/owner/gpus" : null);
  const [agree, setAgree] = useState(false);
  const [pick, setPick] = useState<string[] | null>(null);
  const [rent, setRent] = useState({ count: 8, hours: 24, need_fabric: false });
  const sign = useAction(async () => { set(await api<Pool>(`/api/pools/${id}/sign`, { terms_hash: p!.terms_hash, agree })); setAgree(false); });
  const contribute = useAction(async () => { set(await api<Pool>(`/api/pools/${id}/contribute`, { gpu_ids: pick })); setPick(null); });
  const doRent = useAction(async () => { const r = await api<RentalFull & { allocation: string }>(`/api/pools/${id}/rent`, rent); nav(`/rentals/${r.id}`); });
  const offer = useAction(async () => { const d = await api<Deal>("/api/deals", { pool_id: id, selection: "available" }); nav(`/deals/${d.id}`); });
  if (!p) return <Page title="Pool"><Skeleton rows={8} /></Page>;
  const myContribution = p.gpu_ids && mine.data ? mine.data.gpus.filter(g => p.gpu_ids!.includes(g.id)).map(g => g.id) : [];
  const selected = pick ?? myContribution;
  const signedCount = p.members.filter(m => m.signed).length;
  return (
    <Page title={p.name} sub={<>{p.id} · manager {p.manager} · {p.kind === "cluster" ? "one shared fabric: can run one training job" : "several sites/fabrics: sold for separate jobs"}</>}
      actions={<StatusBadge s={p.status === "active" ? "active" : "draft"} />}>
      <div className="grid g4">
        <Stat label="Owners" value={p.members.length} hint={`${signedCount} of ${p.members.length} signed`} icon={<Users size={14} />} />
        <Stat label="GPUs" value={`${p.free} / ${p.gpus}`} hint="free / total" />
        <Stat label="Kind" value={p.kind === "cluster" ? "Training cluster" : "Fleet"} hint={p.fabrics.length ? `fabrics: ${p.fabrics.join(", ")}` : `sites: ${p.sites.length}`} icon={<Network size={14} />} />
        <Stat label="Price" value={p.rate_per_gpu_hr ? `${fmtMoney(p.rate_per_gpu_hr, true)}/GPU-hr` : "–"} hint={`manager fee ${p.terms.manager_fee_pct}%`} />
      </div>
      {p.status !== "active" && <Callout tone="warn">This pool is forming. It goes live only when every member has signed the current agreement. Any change to terms or contributed GPUs clears all signatures.</Callout>}
      <div className="grid g2">
        <Card title="Members" pad={false}>
          {p.members.map(m => (
            <div key={m.owner} className="list-item" style={{ cursor: "default" }}>
              {m.signed ? <CheckCircle2 size={18} color="var(--good)" /> : <PenLine size={18} color="var(--text-3)" />}
              <div style={{ flex: 1 }}><b>{m.owner}</b>{m.owner === p.manager && <span className="tag" style={{ marginLeft: 6 }}>manager</span>}
                <div className="small faint">{m.gpus} GPUs · {m.healthy} healthy{m.min_level != null ? ` · lowest level L${m.min_level}` : ""}</div></div>
              <span className="small muted">{m.signed ? `signed ${fmtTime(m.signed_at)}` : "not signed"}</span>
            </div>))}
        </Card>
        <Card title="How the pool splits up">
          {p.units.length === 0 ? <div className="small muted">No usable GPUs yet.</div> : (
            <div className="stack" style={{ gap: 8 }}>{p.units.map((u, i) => (
              <div key={i} className="issue row">
                <Badge tone={u.kind === "cluster" ? "info" : "neutral"}>{u.kind === "cluster" ? "training cluster" : "fleet"}</Badge>
                <div style={{ flex: 1 }}><b>{u.gpus} × {u.model}</b><div className="small faint">{u.nodes} nodes · owners {u.owners.join(", ")}{u.fabric ? ` · fabric ${u.fabric}` : ""} · avg health {u.avg_score}</div></div>
                <span className="num small">{fmtMoney(u.rate_per_hr, true)}/hr</span>
              </div>))}</div>)}
          <div className="faint small" style={{ marginTop: 10 }}>Only GPUs on one fabric can run a single training job; whole clean nodes only.</div>
        </Card>
      </div>

      {p.you_are_member && (
        <Card title="Your part">
          <div className="stack" style={{ gap: 12 }}>
            <div className="small muted">Pick which of your GPUs are in this pool (changing this clears every signature).</div>
            <div style={{ maxHeight: 220, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 8 }}>
              {(mine.data?.gpus ?? []).filter(g => !g.busy || p.gpu_ids?.includes(g.id)).map(g => (
                <label key={g.id} className="list-item" style={{ cursor: "pointer" }}>
                  <input type="checkbox" checked={selected.includes(g.id)} onChange={e => setPick(e.target.checked ? [...selected, g.id] : selected.filter(x => x !== g.id))} />
                  <span style={{ flex: 1 }}>{g.model} <span className="mono faint small">{g.id}</span></span><LevelBadge level={g.level} synthetic={g.synthetic} />
                </label>))}
            </div>
            <div className="row"><button className="btn" disabled={!pick || contribute.busy} onClick={() => contribute.run()}>Save my GPUs</button><ErrorText error={contribute.error} /></div>
            <hr className="sep" style={{ margin: 0 }} />
            <div className="small muted">Agreement: fee {p.terms.manager_fee_pct}% · exit notice {p.terms.exit_notice_days} days · min level L{p.terms.min_level_to_join} · {p.terms.breach_policy} {p.terms.sale_rule} Law: {p.terms.governing_law}. {p.terms.dispute_resolution}</div>
            <div className="faint small">Fingerprint <span className="mono">{p.terms_hash.slice(0, 24)}…</span> covers the terms and exactly who contributes which GPUs.</div>
            {!p.members.find(m => m.owner === user?.owner_ref)?.signed && (
              <><label className="check"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />I agree to this pool agreement for the GPUs listed above. This is a demo agreement, not legal advice.</label>
                <div className="row"><button className="btn primary" disabled={!agree || sign.busy} onClick={() => sign.run()}><Handshake size={15} />Sign</button><ErrorText error={sign.error} /></div></>)}
          </div>
        </Card>
      )}

      {p.status === "active" && user?.role === "renter" && (
        <Card title="Rent or buy from this pool">
          <div className="stack" style={{ gap: 12 }}>
            {p.listing.for_rent && <div className="row">
              <input className="input num" style={{ width: 90 }} type="number" min={1} value={rent.count} onChange={e => setRent({ ...rent, count: +e.target.value || 1 })} /> GPUs for
              <input className="input num" style={{ width: 90 }} type="number" min={1} value={rent.hours} onChange={e => setRent({ ...rent, hours: +e.target.value || 1 })} /> hours
              <label className="check"><input type="checkbox" checked={rent.need_fabric} onChange={e => setRent({ ...rent, need_fabric: e.target.checked })} />One training job</label>
              <button className="btn primary" disabled={doRent.busy} onClick={() => doRent.run()}><Timer size={15} />Rent</button></div>}
            {p.listing.for_sale && <div className="row"><button className="btn" disabled={offer.busy} onClick={() => offer.run()}><ShoppingCart size={15} />Make an offer on every free GPU</button>
              <span className="small muted">Every owner whose GPUs are included must accept.</span></div>}
            <ErrorText error={doRent.error || offer.error} />
          </div>
        </Card>
      )}
      <Readiness target={{ kind: "pool", id: p.id, intent: "rent", count: Math.min(8, Math.max(1, p.free)) }} title="Readiness check for this pool" />
    </Page>
  );
}
