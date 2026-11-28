import { useState } from "react";
import { Activity, Cpu, FileSignature, Flag, ListChecks, Timer, Users } from "lucide-react";
import { api, fmtTime, type Spend } from "../lib/api";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Callout, Card, ErrorText, Skeleton, Stat } from "../components/ui";

interface Measurement { value: string; kind: string; label: string; added_by: number | null; added: number }

function Measurements() {
  const { data, set } = useApi<Measurement[]>("/api/admin/measurements");
  const [f, setF] = useState({ kind: "snp", value: "", label: "" });
  const add = useAction(async () => { set(await api<Measurement[]>("/api/admin/measurements", f)); setF({ ...f, value: "", label: "" }); });
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><Cpu size={16} />Approved agent images (for level 4)</span>}>
      <div className="stack" style={{ gap: 12 }}>
        <Callout tone="info">A machine is hardware-attested only if its confidential VM runs an approved GPUProof agent image. Add the launch measurement of each image you build and publish: SNP = 48-byte measurement in hex; TDX = <span className="mono">tdx:MRTD:RTMR0:RTMR1:RTMR2</span>.</Callout>
        <div className="row">
          <select className="input" style={{ width: 120 }} value={f.kind} onChange={e => setF({ ...f, kind: e.target.value })}><option value="snp">AMD SNP</option><option value="tdx">Intel TDX</option></select>
          <input className="input mono" style={{ flex: 2 }} placeholder="measurement" value={f.value} onChange={e => setF({ ...f, value: e.target.value.trim().toLowerCase() })} />
          <input className="input" style={{ flex: 1 }} placeholder="label, e.g. agent v1.0 Ubuntu 24.04" value={f.label} onChange={e => setF({ ...f, label: e.target.value })} />
          <button className="btn primary" disabled={add.busy || f.value.length < 96 || f.label.length < 3} onClick={() => add.run()}>Approve</button>
        </div>
        <ErrorText error={add.error} />
        {!data ? <Skeleton /> : data.length === 0 ? <div className="small muted">No images approved yet, so no machine can reach level 4.</div> : (
          <div className="table-wrap"><table className="tbl small"><thead><tr><th>Kind</th><th>Label</th><th>Measurement</th><th>Added</th></tr></thead>
            <tbody>{data.map(m => <tr key={m.value}><td>{m.kind.toUpperCase()}</td><td>{m.label}</td><td className="mono">{m.value.slice(0, 40)}…</td><td className="muted">{fmtTime(m.added)}</td></tr>)}</tbody></table></div>)}
      </div>
    </Card>
  );
}

interface Overview { users: number; rentals: number; orders: number; slas_active: number; rule_changes: number; second_opinion_disagreements: number; spend: Spend }
interface AuditRow { time: number; username: string | null; action: string; detail: Record<string, unknown> }

export default function Admin() {
  const o = useApi<Overview>("/api/admin/overview");
  const audit = useApi<AuditRow[]>("/api/admin/audit");
  return (
    <Page title="Audit & spend" sub="Who did what, and what the model has cost. The audit log is append-only.">
      {!o.data ? <Skeleton /> : (
        <div className="grid g3">
          <Stat label="Users" value={o.data.users} icon={<Users size={14} />} />
          <Stat label="Rentals / mock orders" value={`${o.data.rentals} / ${o.data.orders}`} icon={<Timer size={14} />} />
          <Stat label="Active SLAs" value={o.data.slas_active} icon={<FileSignature size={14} />} />
          <Stat label="Network rule changes" value={o.data.rule_changes} icon={<ListChecks size={14} />} />
          <Stat label="Second-opinion disagreements" value={o.data.second_opinion_disagreements} icon={<Flag size={14} />} hint="Reports worth a human look" />
          <Stat label="Model spend" value={`$${o.data.spend.spent_usd.toFixed(4)}`} icon={<Activity size={14} />}
            hint={`of $${o.data.spend.limit_usd.toFixed(2)} · ${o.data.spend.calls} calls · ${o.data.spend.live ? "live" : "model off"}`} />
        </div>
      )}
      <Measurements />
      <Card title="Audit log · latest 200" pad={false}>
        {!audit.data ? <div className="card-b"><Skeleton /></div> : (
          <div className="table-wrap" style={{ maxHeight: 520 }}><table className="tbl">
            <thead><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th></tr></thead>
            <tbody>{audit.data.map((a, i) => (
              <tr key={i}><td className="muted small">{fmtTime(a.time)}</td><td>{a.username ?? "–"}</td><td><span className="tag">{a.action}</span></td>
                <td className="mono small muted" style={{ whiteSpace: "normal" }}>{JSON.stringify(a.detail)}</td></tr>))}</tbody>
          </table></div>
        )}
      </Card>
    </Page>
  );
}
