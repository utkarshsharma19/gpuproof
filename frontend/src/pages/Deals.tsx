import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Handshake, PackageCheck, Scale, ShieldCheck, Truck, Wallet } from "lucide-react";
import { api, fmtMoney, fmtTime, type Deal } from "../lib/api";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Badge, Battery, Callout, Card, Empty, ErrorText, LevelBadge, Skeleton, Stat, Steps, VerdictBadge } from "../components/ui";
import { Readiness } from "../components/Readiness";

const STEPS = ["Offer", "Agreed", "Inspected", "Escrow", "Shipped", "Delivered"];
const STEP_OF: Record<string, number> = { offered: 0, countered: 0, accepted: 1, inspected: 2, inspection_failed: 2,
  escrow_funded: 3, shipped: 4, disputed: 5, completed: 6, refunded: 5, cancelled: 0, declined: 0 };
const TONE: Record<string, "good" | "warn" | "bad" | "neutral" | "info"> = {
  completed: "good", inspected: "good", escrow_funded: "info", shipped: "info", offered: "warn", countered: "warn",
  accepted: "info", inspection_failed: "bad", disputed: "bad", refunded: "neutral", cancelled: "neutral", declined: "neutral" };

export function DealsList() {
  const { data } = useApi<Deal[]>("/api/deals");
  return (
    <Page title="Deals" sub="Buying and selling GPUs and clusters: offer, inspection, escrow, shipping, delivery check.">
      <Card pad={false}>
        {!data ? <div className="card-b"><Skeleton /></div> : data.length === 0 ? <Empty title="No deals yet">Make an offer on a <Link to="/clusters">cluster</Link> or a <Link to="/?mode=buy">GPU</Link>.</Empty> : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>Deal</th><th>You are</th><th>What</th><th>Status</th><th className="r">Asking</th><th className="r">Offer / price</th><th>Updated</th></tr></thead>
            <tbody>{data.map(d => (
              <tr key={d.id} className="clickable" onClick={() => (location.href = `/deals/${d.id}`)}>
                <td className="mono"><Link to={`/deals/${d.id}`}>{d.id}</Link></td><td style={{ textTransform: "capitalize" }}>{d.you_are}</td>
                <td>{d.gpu_ids.length} GPU{d.gpu_ids.length > 1 ? "s" : ""}{d.cluster_id && <span className="faint"> · {d.cluster_id}</span>}</td>
                <td><Badge tone={TONE[d.status]}>{d.status.replace("_", " ")}</Badge></td>
                <td className="r num">{fmtMoney(d.asking)}</td><td className="r num">{fmtMoney(d.price ?? d.offer)}</td>
                <td className="muted small">{fmtTime(d.updated)}</td></tr>))}</tbody>
          </table></div>
        )}
      </Card>
    </Page>
  );
}

export function DealPage() {
  const { id = "" } = useParams();
  const { data: d, set, error } = useApi<Deal>(`/api/deals/${encodeURIComponent(id)}`);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const act = useAction(async (action: string) => {
    set(await api<Deal>(`/api/deals/${id}/act`, { action, amount: amount ? Number(amount) : undefined, note }));
    setAmount(""); setNote("");
  });
  if (error) return <Page title="Deal"><ErrorText error={error} /></Page>;
  if (!d) return <Page title="Deal"><Skeleton rows={8} /></Page>;
  const me = d.you_are;
  const closed = ["completed", "refunded", "cancelled", "declined"].includes(d.status);
  const btn = (action: string, label: string, primary = false, Icon = Handshake) => (
    <button key={action} className={`btn ${primary ? "primary" : ""}`} disabled={act.busy} onClick={() => act.run(action)}><Icon size={14} />{label}</button>);

  const actions: JSX.Element[] = [];
  if (me === "seller" && d.status === "offered") actions.push(btn("accept", `Accept ${fmtMoney(d.offer)}`, true), btn("counter", "Counter"), btn("decline", "Decline"));
  if (me === "buyer" && d.status === "countered") actions.push(btn("accept_counter", `Accept ${fmtMoney(d.offer)}`, true), btn("counter", "Counter back"), btn("decline", "Walk away"));
  if (me === "buyer" && (d.status === "inspected" || d.status === "inspection_failed")) actions.push(btn("fund_escrow", `Fund escrow ${fmtMoney(d.price)}`, true, Wallet));
  if (me === "seller" && d.status === "escrow_funded") actions.push(btn("ship", "Mark shipped", true, Truck));
  if (me === "buyer" && d.status === "shipped") actions.push(btn("accept_delivery", "Check health and accept delivery", true, PackageCheck), btn("dispute", "Open dispute", false, Scale));
  if (me === "admin" && d.status === "disputed") actions.push(btn("release", "Release to seller", true), btn("refund", "Refund buyer"));
  if ((me === "buyer" || me === "seller") && ["offered", "countered", "accepted", "inspected", "inspection_failed"].includes(d.status)) actions.push(btn("cancel", "Cancel deal"));
  const needsAmount = actions.some(a => a.key === "counter");
  const needsNote = actions.some(a => a.key === "ship" || a.key === "dispute");

  return (
    <Page title={`Deal ${d.id}`} sub={<>{d.kind === "cluster" ? <>Cluster <Link to={`/clusters/${d.cluster_id}`}>{d.cluster_id}</Link></> : "Single GPU"} · {d.gpu_ids.length} GPU{d.gpu_ids.length > 1 ? "s" : ""} · seller {d.seller_ref} · buyer {d.buyer} · you are the {me}</>}
      actions={<Badge tone={TONE[d.status]}>{d.status.replace("_", " ")}</Badge>}>
      <Card><Steps steps={STEPS} current={STEP_OF[d.status] ?? 0} failed={["inspection_failed", "disputed"].includes(d.status)} /></Card>
      <div className="grid g4">
        <Stat label="Asking (health-adjusted)" value={fmtMoney(d.asking)} />
        <Stat label={d.price ? "Agreed price" : "Current offer"} value={fmtMoney(d.price ?? d.offer)} hint={d.price ? "" : d.status === "countered" ? "counter from seller" : "from buyer"} />
        <Stat label="Inspection" value={d.inspection ? (d.inspection.ok ? "Passed" : "Issues found") : "Not yet"} hint={d.inspection ? `snapshot ${d.inspection.snapshot.hash.slice(0, 12)}…` : "runs when terms are agreed"} icon={<ShieldCheck size={14} />} />
        <Stat label="Delivery check" value={d.delivery ? (d.delivery.ok ? "Matches" : "Worse") : "Not yet"} hint={d.shipping ? `shipped: ${d.shipping.note}` : ""} icon={<PackageCheck size={14} />} />
      </div>
      {!closed && (
        <Card title="Your next step">
          {actions.length === 0 ? <div className="muted small">Waiting for the {me === "buyer" ? "seller" : "buyer"}.</div> : (
            <div className="stack">
              {needsAmount && <div className="row"><span className="small muted">Counter amount (USD)</span><input className="input num" style={{ width: 160 }} type="number" min={1} value={amount} onChange={e => setAmount(e.target.value)} /></div>}
              {needsNote && <div className="row"><span className="small muted">{me === "seller" ? "Tracking number or handover note" : "What is wrong"}</span><input className="input" style={{ maxWidth: 360 }} value={note} onChange={e => setNote(e.target.value)} /></div>}
              <div className="row">{actions}</div>
              <ErrorText error={act.error} />
            </div>
          )}
          <div className="faint small" style={{ marginTop: 10 }}>{d.note}</div>
        </Card>
      )}
      {d.status === "completed" && <Callout tone="good">Done. Ownership of {d.gpu_ids.length} GPU{d.gpu_ids.length > 1 ? "s" : ""} moved to {d.buyer}. {me === "buyer" && <>They are now under <Link to="/owner">My GPUs</Link>, ready to rent out or resell.</>}</Callout>}
      {d.inspection && !d.inspection.ok && <Callout tone="bad"><b>Inspection found problems.</b> {d.inspection.problems.join(" ")} The buyer can still go ahead knowingly, or cancel.</Callout>}
      {d.delivery && !d.delivery.ok && <Callout tone="bad"><b>Delivery check failed:</b> {d.delivery.worse.map(w => `${w.gpu} was ${w.before}, now ${w.now ?? "unknown"}`).join("; ")}. Open a dispute; an admin decides refund or release.</Callout>}

      <Readiness target={{ kind: "deal", id: d.id, intent: "buy" }} title="Is this purchase set up correctly?" />
      <div className="grid g2">
        <Card title={`GPUs · ${d.gpus.length}`} pad={false}>
          <div style={{ maxHeight: 420, overflowY: "auto" }}>
            {d.gpus.map(g => {
              const snap = d.inspection?.snapshot.gpus[g.id];
              return (
                <div key={g.id} className="list-item" onClick={() => (location.href = `/?gpu=${g.id}`)}>
                  <Battery score={g.score} />
                  <div style={{ flex: 1 }}><div style={{ fontWeight: 550 }}>{g.model}</div><div className="mono faint small">{g.id}{snap && snap.verdict !== g.verdict ? ` · was ${snap.verdict} at inspection` : ""}</div></div>
                  <LevelBadge level={g.level} synthetic={g.synthetic} /><VerdictBadge v={g.verdict} />
                </div>);
            })}
          </div>
        </Card>
        <Card title="History">
          <div className="timeline">
            {d.history.map((h, i) => (
              <div key={i} className="ev">
                <div><b style={{ textTransform: "capitalize" }}>{h.by}</b> · {h.action.replace("_", " ")}{h.amount ? ` · ${fmtMoney(h.amount)}` : ""}</div>
                <div className="small faint">{fmtTime(h.time)}{h.note ? ` · ${h.note}` : ""}</div>
              </div>))}
          </div>
        </Card>
      </div>
    </Page>
  );
}
