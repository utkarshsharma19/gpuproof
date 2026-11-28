import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { CheckCircle2, FileSignature, Gavel, PenLine, Scale, ScanSearch, XCircle } from "lucide-react";
import { api, fmtTime, type SlaCheck, type Sla, type Terms } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Battery, Callout, Card, Empty, ErrorText, Skeleton, StatusBadge, VerdictBadge } from "../components/ui";

const NUM_TERMS: [keyof Terms, string, string, number?][] = [
  ["uptime_pct", "Uptime", "%", 0.1], ["max_temp_c", "Max temperature", "°C"],
  ["max_thermal_throttle_min_per_day", "Max heat throttling", "min/day"],
  ["max_uncorrectable_ecc_per_week", "Max uncorrectable memory errors", "per week"],
  ["bus_drops_allowed", "Bus drops allowed", "per week"], ["min_pcie_width", "Min PCIe link width", "lanes"],
  ["response_hours", "Owner response time", "hours"], ["warranty_months", "Warranty", "months"],
  ["credit_pct_per_breach", "Service credit per breach", "%"], ["max_credit_pct", "Max total credit", "%"],
];
const TEXT_TERMS: [keyof Terms, string][] = [
  ["governing_law", "Governing law"], ["dispute_resolution", "Dispute resolution"],
  ["liability_cap", "Liability cap"], ["data_use", "Data use"],
];
const TERM_LABEL = Object.fromEntries(NUM_TERMS.map(([k, l]) => [k, l]));

export default function SlaPage() {
  const [params, setParams] = useSearchParams();
  const { data: list, reload } = useApi<Sla[]>("/api/slas");
  const id = params.get("id");
  useEffect(() => { if (!id && list?.length) setParams({ id: list[0].id }); }, [list]); // eslint-disable-line
  return (
    <Page title="Service level agreements" sub="Drafted automatically from each rental, signed by both sides, and checked against the GPU's health data.">
      <div className="grid g-side">
        <Card title="Agreements" pad={false}>
          {!list ? <div className="card-b"><Skeleton /></div> : list.length === 0 ? (
            <Empty icon={<FileSignature size={26} />} title="No SLAs yet">An SLA draft is created when a GPU is rented. <Link to="/">Browse the market</Link>.</Empty>
          ) : list.map(s => (
            <div key={s.id} className={`list-item ${s.id === id ? "active" : ""}`} onClick={() => setParams({ id: s.id })}>
              <Battery score={s.health?.score} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 550 }}>{s.gpu_model ?? s.gpu}</div>
                <div className="faint small">{s.owner} ↔ {s.renter}</div>
              </div>
              <div className="stack" style={{ gap: 4, alignItems: "flex-end" }}>
                <StatusBadge s={s.status} />
                {s.last_check && <StatusBadge s={s.last_check.result.status} />}
              </div>
            </div>
          ))}
        </Card>
        {id ? <SlaDetail key={id} id={id} onChange={reload} /> : <Card><Empty title="Pick an agreement" /></Card>}
      </div>
    </Page>
  );
}

function SlaDetail({ id, onChange }: { id: string; onChange: () => void }) {
  const { user } = useAuth();
  const { data: s, set } = useApi<Sla>(`/api/slas/${encodeURIComponent(id)}`);
  const [terms, setTerms] = useState<Terms | null>(null);
  const [agree, setAgree] = useState(false);
  const [check, setCheck] = useState<SlaCheck | null>(null);
  useEffect(() => { if (s) { setTerms(s.terms); setCheck(s.last_check); } }, [s]);
  const save = useAction(async () => { set(await api<Sla>(`/api/slas/${id}/terms`, { terms })); setAgree(false); onChange(); });
  const sign = useAction(async () => { set(await api<Sla>(`/api/slas/${id}/sign`, { terms_hash: s!.terms_hash, agree })); onChange(); });
  const run = useAction(async () => { setCheck(await api<SlaCheck>(`/api/slas/${id}/check`, {})); onChange(); });
  if (!s || !terms) return <Card><Skeleton rows={8} /></Card>;

  const locked = s.status === "active";
  const dirty = JSON.stringify(terms) !== JSON.stringify(s.terms);
  const mySig = user?.role === "owner" ? s.owner_signed : user?.role === "renter" ? s.renter_signed : null;
  const canSign = (user?.role === "owner" || user?.role === "renter") && !mySig && !dirty;
  const setT = (k: keyof Terms, v: string | number) => setTerms({ ...terms, [k]: v });

  return (
    <div className="stack" style={{ gap: 16 }}>
      <Card title={<span className="row" style={{ gap: 10 }}>{s.gpu_model ?? s.gpu} <StatusBadge s={s.status} /></span>}
        right={<span className="faint small mono">{s.id} · rental {s.rental}</span>}>
        <div className="grid g2">
          <div className="verdict-box" style={{ alignItems: "flex-start" }}>
            <div className="stack" style={{ gap: 8 }}>
              <div className="section-title" style={{ margin: 0 }}>AI health report</div>
              <div className="row"><Battery score={s.health?.score} size="lg" /><VerdictBadge v={s.health?.verdict} /></div>
              <div className="small muted">From the GPU's telemetry. <Link to={`/?gpu=${s.gpu}`}>{s.gpu}</Link></div>
            </div>
          </div>
          <div className="verdict-box" style={{ alignItems: "flex-start" }}>
            <div className="stack" style={{ gap: 8, width: "100%" }}>
              <div className="section-title" style={{ margin: 0 }}>Against this SLA</div>
              {check ? (
                <>
                  <div className="row">
                    {check.result.status === "compliant" ? <CheckCircle2 size={28} color="var(--good)" /> : <XCircle size={28} color="var(--bad)" />}
                    <div><div style={{ fontSize: 18, fontWeight: 650 }}>{check.result.status === "compliant" ? "Compliant" : `${check.result.breaches} term${check.result.breaches > 1 ? "s" : ""} broken`}</div>
                      <div className="small muted">Service credit owed: <b className="num">{check.result.credit_pct}%</b> of rental fees</div></div>
                  </div>
                  <div className="faint small">Checked {fmtTime(check.time)}{check.signed ? "" : " · SLA not yet signed by both sides"}</div>
                </>
              ) : <div className="small muted">Not checked yet.</div>}
              <div><button className="btn primary sm" disabled={run.busy} onClick={() => run.run()}><ScanSearch size={14} />{run.busy ? "Checking…" : "Check now"}</button></div>
              <ErrorText error={run.error} />
            </div>
          </div>
        </div>
      </Card>

      {check && (
        <Card title={<span className="row" style={{ gap: 8 }}><Gavel size={16} />What the check found</span>}>
          <div className="stack" style={{ gap: 14 }}>
            <Callout tone={check.result.status === "compliant" ? "good" : "bad"}>
              {check.explanation.summary}
              <div className="small faint" style={{ marginTop: 4 }}>Written by {check.explanation.source === "ember" ? "Muse Ember" : check.explanation.source === "mock" ? "the offline mock" : "—"}. {check.note}</div>
            </Callout>
            {(check.explanation.actions.owner || check.explanation.actions.renter) && (
              <div className="grid g2">
                <div className="issue"><div className="section-title" style={{ marginBottom: 6 }}>Owner should</div>{check.explanation.actions.owner}</div>
                <div className="issue"><div className="section-title" style={{ marginBottom: 6 }}>Renter can</div>{check.explanation.actions.renter}</div>
              </div>
            )}
            <div className="table-wrap">
              <table className="tbl">
                <thead><tr><th>Term</th><th>Result</th><th>What the data shows</th><th>Evidence</th></tr></thead>
                <tbody>{check.result.findings.map(f => (
                  <tr key={f.term}>
                    <td>{TERM_LABEL[f.term] ?? f.term}</td>
                    <td><StatusBadge s={f.status} />{!f.measured && <span className="tag" style={{ marginLeft: 6 }}>estimated</span>}</td>
                    <td style={{ whiteSpace: "normal", minWidth: 260 }}>{f.text}</td>
                    <td className="mono small">{f.evidence.map(e => `${e.ref}=${e.value ?? "–"}`).join(", ") || "–"}</td>
                  </tr>))}</tbody>
              </table>
            </div>
          </div>
        </Card>
      )}

      <Card title={<span className="row" style={{ gap: 8 }}><PenLine size={16} />Terms</span>}
        right={locked ? <span className="small muted">Locked — signed by both sides</span> : <span className="small muted">Any edit clears both signatures</span>}>
        <div className="stack" style={{ gap: 16 }}>
          <div className="grid g3">
            {NUM_TERMS.map(([k, label, unit, step]) => (
              <label key={k} className="field"><span>{label} <span className="faint">({unit})</span></span>
                <input className="input num" type="number" step={step ?? 1} disabled={locked} value={terms[k] as number} onChange={e => setT(k, Number(e.target.value))} /></label>
            ))}
          </div>
          <div className="grid g2">
            {TEXT_TERMS.map(([k, label]) => (
              <label key={k} className="field"><span>{label}</span>
                <textarea className="input" style={{ minHeight: 62 }} disabled={locked} maxLength={400} value={terms[k] as string} onChange={e => setT(k, e.target.value)} /></label>
            ))}
          </div>
          {!locked && <div className="row"><button className="btn" disabled={!dirty || save.busy} onClick={() => save.run()}>Save changes</button>
            {dirty && <button className="btn ghost" onClick={() => setTerms(s.terms)}>Discard</button>}</div>}
          <ErrorText error={save.error} />
        </div>
      </Card>

      <Card title={<span className="row" style={{ gap: 8 }}><FileSignature size={16} />Signatures</span>}>
        <div className="stack" style={{ gap: 14 }}>
          <div className="grid g2">
            {([["Owner", s.owner, s.owner_signed], ["Renter", s.renter, s.renter_signed]] as const).map(([role, who, at]) => (
              <div key={role} className="issue row">
                {at ? <CheckCircle2 size={18} color="var(--good)" /> : <PenLine size={18} color="var(--text-3)" />}
                <div><b>{role}</b> · {who}<div className="small faint">{at ? `Signed ${fmtTime(at)}` : "Not signed"}</div></div>
              </div>
            ))}
          </div>
          <div className="small faint">Terms fingerprint (SHA-256): <span className="mono">{s.terms_hash.slice(0, 32)}…</span> — a signature binds to exactly these terms.</div>
          {canSign && (
            <>
              <label className="check"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />
                I have read these terms and agree to them as the {user!.role}. I understand this is a demo agreement on GPUProof and not legal advice.</label>
              <div className="row"><button className="btn primary" disabled={!agree || sign.busy} onClick={() => sign.run()}><Scale size={15} />Sign as {user!.role}</button></div>
            </>
          )}
          {dirty && <Callout tone="warn">Save your changes before signing.</Callout>}
          <ErrorText error={sign.error} />
        </div>
      </Card>
    </div>
  );
}
