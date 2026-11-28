import { Activity, FileSignature, Flag, ListChecks, Timer, Users } from "lucide-react";
import { fmtTime, type Spend } from "../lib/api";
import { useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Card, Skeleton, Stat } from "../components/ui";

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
