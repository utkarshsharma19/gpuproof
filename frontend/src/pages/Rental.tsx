import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { AlertOctagon, Clock, Copy, FileSignature, KeyRound, Network, Play, Plus, Radio, ShieldCheck, Square, Terminal } from "lucide-react";
import { api, fmtMoney, fmtTime, type NetTest, type Policy, type RentalFull, type Scope } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Badge, Battery, Callout, Card, Empty, ErrorText, LevelBadge, Skeleton, Stat, StatusBadge, Steps, VerdictBadge } from "../components/ui";
import { Readiness } from "../components/Readiness";
import { LivePanel } from "./Alerts";
import { PolicyView, RenterRules } from "../components/NetworkRules";

const STEPS = ["Rented", "SLA signed", "Active", "Ended"];

export function RentalsList() {
  const { user } = useAuth();
  const { data } = useApi<RentalFull[]>("/api/rentals");
  return (
    <Page title="Rentals" sub={user?.owner_ref ? "Rentals you are using, and rentals of your GPUs." : "Everything you have rented."}>
      <Card pad={false}>
        {!data ? <div className="card-b"><Skeleton /></div> : data.length === 0 ? <Empty title="No rentals yet"><Link to="/">Find a GPU</Link> or a <Link to="/clusters">cluster</Link>.</Empty> : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>Rental</th><th>State</th><th>GPUs</th><th>Renter</th><th>Owner</th><th className="r">Used / booked</th><th className="r">Cost so far</th><th>SLA</th></tr></thead>
            <tbody>{data.map(r => (
              <tr key={r.id} className="clickable" onClick={() => (location.href = `/rentals/${r.id}`)}>
                <td className="mono"><Link to={`/rentals/${r.id}`}>{r.id}</Link></td><td><StatusBadge s={r.state} /></td>
                <td>{r.gpu_ids.length}{r.cluster_id && <span className="faint small"> · {r.cluster_id}</span>}</td>
                <td>{r.renter}</td><td className="muted">{r.owner}</td>
                <td className="r num">{r.usage.hours_used.toFixed(1)} / {r.hours} h</td><td className="r num">{fmtMoney(r.usage.cost_so_far, true)}</td>
                <td>{r.sla ? <StatusBadge s={r.sla.status} /> : "–"}</td>
              </tr>))}</tbody>
          </table></div>
        )}
      </Card>
    </Page>
  );
}

export function RentalPage() {
  const { id = "" } = useParams();
  const { user } = useAuth();
  const { data: r, set, reload, error } = useApi<RentalFull>(`/api/rentals/${encodeURIComponent(id)}`);
  const pol = useApi<Policy>(`/api/rentals/${encodeURIComponent(id)}/policy`);
  if (error) return <Page title="Rental"><ErrorText error={error} /></Page>;
  if (!r || !user) return <Page title="Rental"><Skeleton rows={8} /></Page>;
  const isRenter = user.id !== undefined && r.renter === user.username;
  const isOwner = !!user.owner_ref && r.owner === user.owner_ref;
  const step = r.state === "awaiting_sla" ? (r.sla?.status === "proposed" ? 1 : 1) : r.state === "active" ? 2 : 3;
  return (
    <Page title={`Rental ${r.id}`} sub={<>{r.gpu_ids.length} GPU{r.gpu_ids.length > 1 ? "s" : ""}{r.cluster_id && <> from <Link to={`/clusters/${r.cluster_id}`}>{r.cluster_id}</Link></>} · renter {r.renter} · owner {r.owner} · {isRenter ? "you are the renter" : isOwner ? "you are the owner" : "admin view"}</>}
      actions={<StatusBadge s={r.state} />}>
      <Card><Steps steps={STEPS} current={step} /></Card>
      {r.state === "awaiting_sla" && (
        <Callout tone="warn">Waiting for both sides to sign the SLA. Access starts the moment both have signed. <Link to={`/sla?id=${r.sla?.id}`}>Open the SLA</Link></Callout>
      )}
      {r.state === "ended" && <Callout tone="info">Ended {fmtTime(r.ended)} — {r.end_reason}. Final charge {fmtMoney(r.total_usd, true)} for {r.usage.hours_used.toFixed(2)} hours.</Callout>}

      <div className="grid g4">
        <Stat label="Time used" value={`${r.usage.hours_used.toFixed(2)} h`} hint={`of ${r.hours} h booked`} icon={<Clock size={14} />} />
        <Stat label="Time left" value={`${r.usage.hours_left.toFixed(2)} h`} hint={r.usage.ends_at ? `ends ${fmtTime(r.usage.ends_at)}` : "not running"} icon={<Clock size={14} />} />
        <Stat label="Cost so far (test mode)" value={fmtMoney(r.usage.cost_so_far, true)} hint={`${fmtMoney(r.rate_per_hr, true)}/hr for all GPUs`} />
        <Stat label="SLA" value={r.sla ? <StatusBadge s={r.sla.status} /> : "–"} hint={r.sla?.compliance ? `last check: ${r.sla.compliance.replace("_", " ")}${r.sla.credit_pct ? ` · ${r.sla.credit_pct}% credit` : ""}` : "not checked yet"} icon={<FileSignature size={14} />} />
      </div>

      {r.state !== "awaiting_sla" && r.gpu_ids[0]?.startsWith("real-") && (
        <Card title={<span className="row" style={{ gap: 8 }}><Radio size={16} />Live readings and alerts{r.gpu_ids.length > 1 ? ` · ${r.gpu_ids[0]}` : ""}</span>}>
          <LivePanel gid={r.gpu_ids[0]} />
        </Card>)}
      <div className="grid g2">
        {isRenter ? <AccessCard r={r} onChange={set} /> : <OwnerControls r={r} onChange={set} />}
        <Card title={`GPUs in this rental · ${r.gpus.length}`} pad={false}>
          <div style={{ maxHeight: 340, overflowY: "auto" }}>
            {r.gpus.map(g => (
              <div key={g.id} className="list-item" onClick={() => (location.href = `/?gpu=${g.id}`)}>
                <Battery score={g.score} />
                <div style={{ flex: 1 }}><div style={{ fontWeight: 550 }}>{g.model}</div><div className="mono faint small">{g.id}</div></div>
                <LevelBadge level={g.level} synthetic={g.synthetic} /><VerdictBadge v={g.verdict} />
              </div>))}
          </div>
        </Card>
      </div>

      <Readiness target={{ kind: "rental", id: r.id, intent: "rent" }} title="Is this rental set up correctly?" />
      <IncidentsCard r={r} isRenter={isRenter} isOwner={isOwner} onChange={set} />

      <Card title={<span className="row" style={{ gap: 8 }}><Network size={16} />Network</span>}>
        <div className="stack" style={{ gap: 18 }}>
          {isRenter && r.state !== "ended" && pol.data && (
            <RenterRules rentalId={r.id} scope={pol.data.scope as Scope} initialText={r.renter_text} />
          )}
          {!isRenter && pol.data && <PolicyView policy={pol.data} />}
          <NetworkTest rentalId={r.id} last={r.network_test} onDone={reload} />
        </div>
      </Card>
    </Page>
  );
}

function AccessCard({ r, onChange }: { r: RentalFull; onChange: (r: RentalFull) => void }) {
  const [key, setKey] = useState("");
  const [extra, setExtra] = useState(12);
  const add = useAction(async () => { onChange(await api(`/api/rentals/${r.id}/ssh-keys`, { key })); setKey(""); });
  const ext = useAction(async () => onChange(await api(`/api/rentals/${r.id}/extend`, { hours: extra })));
  const end = useAction(async () => onChange(await api(`/api/rentals/${r.id}/end`, { reason: "renter ended early" })));
  const copy = (t: string) => navigator.clipboard?.writeText(t);
  if (r.state !== "active") return <Card title={<span className="row" style={{ gap: 8 }}><Terminal size={16} />Access</span>}>
    <Callout tone="info">{r.state === "ended" ? "This rental has ended. Access is closed." : "Access details appear here once both sides sign the SLA."}</Callout></Card>;
  const a = r.access!;
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><Terminal size={16} />Your access</span>}
      right={a.real ? <Badge tone="good">live on the owner's machine</Badge> : <Badge tone="warn">waiting for the machine</Badge>}>
      <div className="stack" style={{ gap: 14 }}>
        <div className="field"><span>SSH</span>
          {a.ssh ? <div className="row"><code className="code" style={{ flex: 1 }}>{a.ssh}</code><button className="btn sm" onClick={() => copy(a.ssh!)}><Copy size={13} /></button></div>
            : <div className="small muted">{a.note}</div>}
          {a.ssh && <div className="small faint">Use the private key that matches the public key you added: <span className="mono">ssh -i ~/.ssh/id_ed25519 …</span>. You get a normal user account with GPU access, no admin rights. It is removed when the rental ends.</div>}</div>
        {a.jupyter && <div className="field"><span>Jupyter</span><div className="row"><code className="code" style={{ flex: 1 }}>{a.jupyter}</code><button className="btn sm" onClick={() => copy(a.jupyter!)}><Copy size={13} /></button></div></div>}
        <div className="field"><span>SSH keys</span>
          {a.ssh_keys.map(k => <div key={k.fingerprint} className="small mono muted"><KeyRound size={12} /> {k.fingerprint} {k.comment}</div>)}
          <div className="row"><input className="input mono" placeholder="ssh-ed25519 AAAA… you@laptop" value={key} onChange={e => setKey(e.target.value)} />
            <button className="btn" disabled={!key.trim() || add.busy} onClick={() => add.run()}><Plus size={14} />Add</button></div>
          <ErrorText error={add.error} /></div>
        {a.real && <div className="faint small">{a.note}</div>}
        <hr className="sep" style={{ margin: 0 }} />
        <div className="row">
          <input className="input num" style={{ width: 80 }} type="number" min={1} value={extra} onChange={e => setExtra(+e.target.value || 1)} aria-label="Hours to add" />
          <button className="btn" disabled={ext.busy} onClick={() => ext.run()}><Play size={14} />Extend</button>
          <span className="spacer" />
          <button className="btn danger" disabled={end.busy} onClick={() => confirm("End this rental now? You pay only for time used.") && end.run()}><Square size={13} />End rental</button>
        </div>
        <ErrorText error={ext.error || end.error} />
      </div>
    </Card>
  );
}

function OwnerControls({ r, onChange }: { r: RentalFull; onChange: (r: RentalFull) => void }) {
  const [reason, setReason] = useState("");
  const end = useAction(async () => onChange(await api(`/api/rentals/${r.id}/end`, { reason })));
  return (
    <Card title="Owner view">
      <div className="stack" style={{ gap: 12 }}>
        <Callout tone="info">You see usage, health, incidents and network rules for this rental. The renter's access details and keys stay private to them.</Callout>
        <div className="small muted">Started {fmtTime(r.activated)} · booked {r.hours} h · earning {fmtMoney(r.rate_per_hr, true)}/hr (test mode)</div>
        {r.state !== "ended" && (
          <div className="stack">
            <label className="field"><span>End this rental (reason is shown to the renter)</span>
              <input className="input" value={reason} maxLength={300} onChange={e => setReason(e.target.value)} placeholder="e.g. renter broke acceptable use" /></label>
            <div><button className="btn danger" disabled={reason.trim().length < 3 || end.busy} onClick={() => end.run()}><Square size={13} />End rental</button></div>
            <ErrorText error={end.error} />
          </div>
        )}
      </div>
    </Card>
  );
}

function IncidentsCard({ r, isRenter, isOwner, onChange }: { r: RentalFull; isRenter: boolean; isOwner: boolean; onChange: (r: RentalFull) => void }) {
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const open = useAction(async () => { onChange(await api(`/api/rentals/${r.id}/incidents`, { reason: text })); setText(""); });
  const act = useAction(async (iid: string, action: string) => onChange(await api(`/api/incidents/${iid}`, { action, note })));
  return (
    <Card title={<span className="row" style={{ gap: 8 }}><AlertOctagon size={16} />Problems reported · {r.incidents.length}</span>}>
      <div className="stack" style={{ gap: 12 }}>
        {r.incidents.length === 0 && <div className="small muted">No problems reported.</div>}
        {r.incidents.map(i => (
          <div key={i.id} className="issue">
            <div className="row"><Badge tone={i.status === "resolved" ? "good" : i.status === "acknowledged" ? "info" : "bad"}>{i.status}</Badge>
              <b>{i.text}</b><span className="spacer" />
              {i.late ? <Badge tone="bad">response late</Badge> : i.status === "open" && <span className="small muted">owner must respond by {fmtTime(i.response_deadline)}</span>}</div>
            <div className="small faint" style={{ marginTop: 4 }}>Opened {fmtTime(i.opened)}{i.acknowledged ? ` · acknowledged ${fmtTime(i.acknowledged)}` : ""}{i.resolved ? ` · resolved ${fmtTime(i.resolved)}` : ""}{i.owner_note ? ` · “${i.owner_note}”` : ""}</div>
            {isOwner && i.status !== "resolved" && (
              <div className="row" style={{ marginTop: 8 }}>
                <input className="input" style={{ maxWidth: 320 }} placeholder="Note to renter" value={note} onChange={e => setNote(e.target.value)} />
                {i.status === "open" && <button className="btn sm" onClick={() => act.run(i.id, "acknowledge")}>Acknowledge</button>}
                <button className="btn sm primary" onClick={() => act.run(i.id, "resolve")}>Mark resolved</button>
              </div>)}
          </div>))}
        {isRenter && r.state === "active" && (
          <div className="row"><input className="input" placeholder="Describe the problem (e.g. GPU 3 keeps resetting)" value={text} maxLength={300} onChange={e => setText(e.target.value)} />
            <button className="btn" disabled={text.trim().length < 3 || open.busy} onClick={() => open.run()}>Report problem</button></div>)}
        <ErrorText error={open.error || act.error} />
        <div className="faint small">Opening a problem starts the owner's SLA response clock.</div>
      </div>
    </Card>
  );
}

function NetworkTest({ rentalId, last, onDone }: { rentalId: string; last: RentalFull["network_test"]; onDone: () => void }) {
  const prev = useApi<NetTest | null>(`/api/rentals/${encodeURIComponent(rentalId)}/network-test`);
  const targets = useApi<{ docker: boolean; vm: boolean }>("/api/network-test/targets");
  const [where, setWhere] = useState<"auto" | "vm" | "docker">("auto");
  const [res, setRes] = useState<NetTest | null>(null);
  const run = useAction(async () => { setRes(await api<NetTest>(`/api/rentals/${rentalId}/network-test?where=${where}`, {})); onDone(); });
  const t = res ?? prev.data;
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="section-title" style={{ margin: 0 }}><ShieldCheck size={13} />Prove the rules work</div>
      <div className="row">
        <div className="seg">
          {([["auto", "Best available"], ["vm", "Real machines"], ["docker", "Containers"]] as const).map(([k, l]) => (
            <button key={k} className={where === k ? "on" : ""} disabled={(k === "vm" && !targets.data?.vm) || (k === "docker" && !targets.data?.docker)}
              onClick={() => setWhere(k)}>{l}</button>))}
        </div>
        <button className="btn primary" disabled={run.busy} onClick={() => run.run()}><ShieldCheck size={15} />{run.busy ? "Testing… (about 40 s)" : "Run network test"}</button>
        {last && !res && <span className="small muted">Last run: {last.passed}/{last.total} probes passed ({last.mode})</span>}
      </div>
      <div className="small muted">Builds the real nftables firewall from these rules and applies it to a test server, then makes real connections from the allowed and blocked addresses.
        <b> Real machines</b>: two Ubuntu VMs on a real network plus this server as an outside vantage{targets.data && !targets.data.vm ? " (not running)" : ""}. <b>Containers</b>: throwaway Docker sandbox{targets.data && !targets.data.docker ? " (Docker is off)" : ""}.</div>
      <ErrorText error={run.error} />
      {t && (
        <>
          <Callout tone={t.mode === "simulated" ? "warn" : t.ok ? "good" : "bad"}>
            {t.mode === "simulated" ? t.note : <><b>{t.passed} of {t.total} probes behaved as the rules say</b> — real connections {t.mode === "vm" ? `on real machines (host ${t.machines?.host}, renter ${t.machines?.client}, outside ${t.machines?.mac})` : "in the container sandbox"}, {t.seconds} s.</>}
          </Callout>
          <div className="table-wrap" style={{ maxHeight: 360 }}>
            <table className="tbl small">
              <thead><tr><th>Result</th><th>From</th><th>Direction</th><th>Connection</th><th>Expected</th><th>Got</th><th>Decided by</th></tr></thead>
              <tbody>{t.probes.map((p, i) => (
                <tr key={i}><td><Badge tone={p.status === "pass" ? "good" : p.status === "not_run" ? "neutral" : "bad"}>{p.status.replace("_", " ")}</Badge></td>
                  <td className="muted">{p.vantage ?? (p.direction === "inbound" ? "renter side" : "host")}</td>
                  <td>{p.direction}</td><td className="mono">{p.proto.toUpperCase()}{p.port ? `:${p.port}` : ""} {p.direction === "inbound" ? "from" : "to"} {p.ip}</td>
                  <td>{p.expect}</td><td>{p.got ?? "–"}</td><td className="mono faint">{p.decided_by}</td></tr>))}</tbody>
            </table>
          </div>
          <details><summary className="small muted" style={{ cursor: "pointer" }}>Generated nftables firewall</summary><pre className="code" style={{ marginTop: 8 }}>{t.nftables}</pre></details>
        </>
      )}
    </div>
  );
}
