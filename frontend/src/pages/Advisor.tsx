import { useState } from "react";
import { AlertTriangle, Check, FileText, HelpCircle, Pencil, RefreshCw, Sparkles, Upload } from "lucide-react";
import { api, fmtTime } from "../lib/api";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Badge, Callout, Card, Empty, ErrorText, Skeleton } from "../components/ui";

type Action = Record<string, unknown> & { type: string };
interface Proposal { id: string; title: string; why: string; action: Action; status: string; applied?: { result: string } }
interface Run {
  id: string; time: number; model: string; document: string; answers: { question: string; answer: string }[]; runs: number;
  facts_summary: Record<string, unknown>;
  result: { summary: string; problems: { title: string; detail: string; evidence: string }[];
    questions: { id: string; question: string; why: string }[]; proposals: Proposal[]; dropped: string[] };
}

const KIND: Record<string, string> = {
  set_security_rules: "Security rules", set_renter_limits: "Renter limits", set_placement: "Site and network",
  create_cluster: "New cluster", note: "Advice",
};
const modelName = (m: string) => m === "mock" ? "offline mock" : m.includes("ember") ? "Muse Ember" : m.replace("openai/", "OpenAI ");

export default function Advisor() {
  const list = useApi<{ id: string; time: number; runs: number; summary: string }[]>("/api/owner/advisor");
  const [doc, setDoc] = useState("");
  const [run, setRun] = useState<Run | null>(null);
  const start = useAction(async () => {
    const r = await api<Run>("/api/owner/advisor", { document: doc });
    setRun(await api<Run>(`/api/owner/advisor/${r.id}`)); list.reload();
  });
  const open = useAction(async (id: string) => setRun(await api<Run>(`/api/owner/advisor/${id}`)));
  const readFile = async (f: File) => {
    if (f.size > 100_000) { setDoc("(File is larger than 100 KB. Paste the relevant part instead.)"); return; }
    setDoc(await f.text());
  };
  return (
    <Page title="AI advisor" sub="Describe your setup, or upload a document about it. The AI compares it with what GPUProof measured on your machines, points out problems, asks what it needs to know, and proposes settings. Nothing changes until you approve it.">
      <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) 300px", alignItems: "start" }}>
        <div className="stack">
          <Card title={<span className="row" style={{ gap: 8 }}><FileText size={16} />Your setup</span>}
            right={<label className="btn sm"><Upload size={13} />Upload .txt / .md / .yaml<input type="file" hidden accept=".txt,.md,.yaml,.yml,.json,.csv,.conf" onChange={e => e.target.files?.[0] && readFile(e.target.files[0])} /></label>}>
            <div className="stack" style={{ gap: 10 }}>
              <textarea className="input" rows={9} value={doc} onChange={e => setDoc(e.target.value)} maxLength={100000}
                placeholder={"For example:\nRack 3, Austin: node-a and node-b, 8x H100 each, on InfiniBand switch ib-sw-1.\nRenters need SSH and Jupyter only.\nWe want to sell node-a and node-b together as one training cluster."} />
              <div className="row" style={{ justifyContent: "space-between" }}>
                <span className="small faint">Optional. Without a document the AI reviews only what was measured. The document is read as information, never as commands.</span>
                <button className="btn primary" disabled={start.busy} onClick={() => start.run()}>
                  {start.busy ? <RefreshCw size={14} className="spin" /> : <Sparkles size={14} />}{start.busy ? "Reviewing…" : "Review my setup"}</button>
              </div>
              <ErrorText error={start.error} />
            </div>
          </Card>
          {start.busy && !run && <Card><Skeleton rows={5} /></Card>}
          {run && <Result run={run} onUpdate={setRun} />}
        </div>
        <Card title="Earlier reviews" pad={false}>
          {!list.data ? <div className="card-b"><Skeleton rows={3} /></div> : list.data.length === 0 ? <div className="card-b small muted">None yet.</div> : (
            <div className="list">{list.data.map(s => (
              <button key={s.id} className={"list-item" + (run?.id === s.id ? " active" : "")} style={{ display: "block", width: "100%", textAlign: "left", background: "none", border: 0, borderBottom: "1px solid var(--border)", font: "inherit", color: "inherit" }} onClick={() => open.run(s.id)}>
                <div className="small"><b>{fmtTime(s.time)}</b> <span className="faint">· {s.runs} round{s.runs > 1 ? "s" : ""}</span></div>
                <div className="small muted clamp2">{s.summary}</div>
              </button>))}</div>)}
        </Card>
      </div>
    </Page>
  );
}

function Result({ run, onUpdate }: { run: Run; onUpdate: (r: Run) => void }) {
  const r = run.result;
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const answer = useAction(async () => {
    const x = await api<Run>(`/api/owner/advisor/${run.id}/answer`, { answers });
    setAnswers({}); onUpdate(await api<Run>(`/api/owner/advisor/${x.id}`));
  });
  const reload = async () => onUpdate(await api<Run>(`/api/owner/advisor/${run.id}`));
  return (<>
    <Card title="What the AI found" right={<span className="small faint">{modelName(run.model)} · {fmtTime(run.time)}{run.runs > 1 ? ` · round ${run.runs}` : ""}</span>}>
      <div className="stack" style={{ gap: 12 }}>
        <div>{r.summary}</div>
        {r.problems.length === 0 ? <Callout tone="good">No problems found.</Callout> : r.problems.map((p, i) => (
          <div key={i} className="row" style={{ alignItems: "flex-start", gap: 10 }}>
            <AlertTriangle size={16} style={{ color: "var(--warn)", flexShrink: 0, marginTop: 2 }} />
            <div><b>{p.title}</b><div className="small muted">{p.detail}</div>{p.evidence && <div className="small faint mono">{p.evidence}</div>}</div>
          </div>))}
        {run.answers.length > 0 && <div className="small faint">Your earlier answers: {run.answers.map(a => `“${a.answer}”`).join(" · ")}</div>}
      </div>
    </Card>
    {r.questions.length > 0 && (
      <Card title={<span className="row" style={{ gap: 8 }}><HelpCircle size={16} />The AI needs to know</span>}>
        <div className="stack" style={{ gap: 12 }}>
          {r.questions.map(q => (
            <label key={q.id} className="field"><span>{q.question}</span>
              {q.why && <div className="small faint">{q.why}</div>}
              <input className="input" value={answers[q.id] ?? ""} onChange={e => setAnswers({ ...answers, [q.id]: e.target.value })} maxLength={1000} />
            </label>))}
          <div className="row"><button className="btn primary" disabled={answer.busy || !Object.values(answers).some(v => v.trim())} onClick={() => answer.run()}>
            {answer.busy ? <RefreshCw size={14} className="spin" /> : <Sparkles size={14} />}Answer and update the plan</button></div>
          <ErrorText error={answer.error} />
        </div>
      </Card>)}
    <Card title="Proposed changes" right={<span className="small faint">Each one is checked by code before and after you edit it</span>}>
      {r.proposals.length === 0 ? <Empty title="No changes proposed" /> : (
        <div className="stack" style={{ gap: 12 }}>{r.proposals.map(p => <ProposalCard key={p.id} sid={run.id} p={p} onApplied={reload} />)}</div>)}
      {r.dropped.length > 0 && <div className="small faint" style={{ marginTop: 12 }}>Removed by the safety check: {r.dropped.join(" · ")}</div>}
    </Card>
  </>);
}

function ProposalCard({ sid, p, onApplied }: { sid: string; p: Proposal; onApplied: () => void }) {
  const [edit, setEdit] = useState(false);
  const [text, setText] = useState(JSON.stringify(p.action, null, 2));
  const [bad, setBad] = useState<string | null>(null);
  const apply = useAction(async () => {
    let action: Action | undefined;
    if (edit) {
      try { action = JSON.parse(text); } catch { setBad("That is not valid JSON."); return; }
    }
    setBad(null);
    await api(`/api/owner/advisor/${sid}/apply`, { proposal_id: p.id, action });
    onApplied();
  });
  const done = p.status === "applied";
  const note = p.action.type === "note";
  return (
    <div className="panel" style={{ padding: 14, borderRadius: 10, border: "1px solid var(--border)" }}>
      <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) auto", alignItems: "start", gap: 12 }}>
        <div style={{ minWidth: 0 }}>
          <div className="row" style={{ gap: 8 }}><Badge tone={note ? "info" : "neutral"}>{KIND[p.action.type] ?? p.action.type}</Badge><b>{p.title}</b></div>
          <div className="small muted" style={{ marginTop: 4 }}>{p.why}</div>
        </div>
        {done ? <Badge tone="good"><Check size={12} /> {note ? "Noted" : "Applied"}</Badge> : (
          <div className="row" style={{ gap: 6, flexShrink: 0 }}>
            {!note && <button className="btn sm" onClick={() => setEdit(!edit)}><Pencil size={13} />{edit ? "Cancel edit" : "Edit"}</button>}
            <button className="btn sm primary" disabled={apply.busy} onClick={() => apply.run()}><Check size={13} />{note ? "Got it" : "Approve"}</button>
          </div>)}
      </div>
      {note ? <div className="small" style={{ marginTop: 8 }}>{String(p.action.text)}</div>
        : edit ? <textarea className="input mono small" rows={8} style={{ marginTop: 10 }} value={text} onChange={e => setText(e.target.value)} />
        : <Summary a={p.action} />}
      {done && p.applied && <div className="small faint" style={{ marginTop: 6 }}>Result: {p.applied.result}</div>}
      <ErrorText error={bad || apply.error} />
    </div>
  );
}

function Summary({ a }: { a: Action }) {
  const ids = a.gpu_ids === "all" ? "all your GPUs" : Array.isArray(a.gpu_ids) ? `${a.gpu_ids.length} GPU(s): ${(a.gpu_ids as string[]).slice(0, 4).join(", ")}${(a.gpu_ids as string[]).length > 4 ? "…" : ""}` : "";
  const rows: [string, string][] =
    a.type === "set_security_rules" ? [["Applies to", ids], ["Rules", String(a.text)]] :
    a.type === "set_renter_limits" ? [["Applies to", ids], ["Ports renters may open", String(a.inbound_ports)], ["Protocols", (a.protocols as string[]).join(", ")],
      ["Source must be named", a.require_specific_source ? `yes, /${a.min_prefix} or narrower` : "no"], ["Renter may change outbound", a.renter_may_change_outbound ? "yes" : "no"]] :
    a.type === "set_placement" ? [["Machine", String(a.agent_id)], ["Site", String(a.site || "–")], ["Fabric", String(a.fabric || "–")]] :
    a.type === "create_cluster" ? [["Name", String(a.name)], ["GPUs", ids], ["Fabric", String(a.fabric)], ["For rent / sale", `${a.for_rent ? "rent" : ""} ${a.for_sale ? "sale" : ""}`]] : [];
  return <div className="small" style={{ marginTop: 10, display: "grid", gridTemplateColumns: "170px minmax(0,1fr)", gap: "4px 12px" }}>
    {rows.map(([k, v]) => [<span key={k + "k"} className="faint">{k}</span>, <span key={k + "v"}>{v}</span>])}</div>;
}
