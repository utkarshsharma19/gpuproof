import { Link } from "react-router-dom";
import { AlertTriangle, CircleDollarSign, FileSignature, Server, Timer } from "lucide-react";
import { fmtMoney, fmtTime, type OwnerGpu, type Rental, type Sla } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Battery, Card, Empty, Skeleton, Stat, StatusBadge, VerdictBadge } from "../components/ui";

export default function Dashboard() {
  const { user } = useAuth();
  const rentals = useApi<Rental[]>("/api/rentals");
  const slas = useApi<Sla[]>("/api/slas");
  const owned = useApi<{ gpus: OwnerGpu[] }>(user?.role === "owner" ? "/api/owner/gpus" : null);
  if (!user) return null;
  const R = rentals.data ?? [], S = slas.data ?? [];
  const mineToSign = S.filter(s => s.status !== "active" && !(user.role === "owner" ? s.owner_signed : s.renter_signed));
  const breaches = S.filter(s => s.last_check?.result.status === "in_breach");
  const total = R.reduce((a, r) => a + r.total_usd, 0);
  const slaFor = (rid: string) => S.find(s => s.rental === rid);

  return (
    <Page title={`Welcome back, ${user.username}`} sub={user.role === "owner" ? "Your fleet, rentals and agreements." : "Your rentals and agreements."}>
      <div className="grid g4">
        {user.role === "owner"
          ? <Stat label="GPUs listed" value={owned.data?.gpus.length ?? "–"} icon={<Server size={14} />} />
          : <Stat label="Active rentals" value={R.length} icon={<Timer size={14} />} />}
        <Stat label={user.role === "owner" ? "Rental income (test mode)" : "Total spent (test mode)"} value={fmtMoney(total)} icon={<CircleDollarSign size={14} />} />
        <Stat label="SLAs waiting for you" value={mineToSign.length} icon={<FileSignature size={14} />} hint={mineToSign.length ? <Link to={`/sla?id=${mineToSign[0].id}`}>Review the next one</Link> : "All signed"} />
        <Stat label="SLAs in breach" value={breaches.length} icon={<AlertTriangle size={14} />} hint="From the last check of each SLA" />
      </div>

      {user.role === "owner" && (
        <Card title="Fleet health" right={<Link to="/owner" className="btn sm">Manage GPUs</Link>} pad={false}>
          {!owned.data ? <div className="card-b"><Skeleton /></div> : (
            <div className="table-wrap"><table className="tbl">
              <thead><tr><th>GPU</th><th>Model</th><th>Health</th><th>Verdict</th><th className="r">Rentals</th><th className="r">Income</th></tr></thead>
              <tbody>{owned.data.gpus.slice(0, 12).map(g => (
                <tr key={g.id}><td className="mono">{g.id} {!g.synthetic && <span className="tag real">real</span>}</td><td>{g.model}</td>
                  <td><Battery score={g.score} /></td><td><VerdictBadge v={g.verdict} /></td>
                  <td className="r num">{g.rentals}</td><td className="r num">{fmtMoney(g.rental_income)}</td></tr>))}</tbody>
            </table></div>
          )}
        </Card>
      )}

      <Card title={user.role === "owner" ? "Rentals of your GPUs" : "Your rentals"} pad={false}
        right={user.role === "renter" && <Link to="/" className="btn sm primary">Find a GPU</Link>}>
        {!rentals.data ? <div className="card-b"><Skeleton /></div> : R.length === 0 ? (
          <Empty icon={<Timer size={26} />} title="No rentals yet">{user.role === "renter" ? <>Pick a healthy GPU on the <Link to="/">market</Link>.</> : "When someone rents one of your GPUs it shows up here."}</Empty>
        ) : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>Rental</th><th>GPU</th><th>{user.role === "owner" ? "Renter" : "Owner"}</th><th>Health</th><th className="r">Hours</th><th className="r">Total</th><th>SLA</th><th>Compliance</th><th>Started</th></tr></thead>
            <tbody>{R.map(r => { const s = slaFor(r.id); return (
              <tr key={r.id}>
                <td className="mono">{r.id}</td><td className="mono">{r.gpu}</td><td>{user.role === "owner" ? r.renter : r.owner}</td>
                <td><Battery score={s?.health?.score} /></td><td className="r num">{r.hours}</td><td className="r num">{fmtMoney(r.total_usd)}</td>
                <td>{s ? <Link to={`/sla?id=${s.id}`}><StatusBadge s={s.status} /></Link> : "–"}</td>
                <td>{s?.last_check ? <StatusBadge s={s.last_check.result.status} /> : <span className="faint small">not checked</span>}</td>
                <td className="muted small">{fmtTime(r.created)}</td>
              </tr>); })}</tbody>
          </table></div>
        )}
      </Card>
    </Page>
  );
}
