import { Fragment, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Bot, Download, FileBarChart, Play, RefreshCw } from "lucide-react";
import { api, fmtTime, type Verdict } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useAction, useApi } from "../lib/hooks";
import { Page } from "../components/Layout";
import { Badge, Battery, Callout, Card, Empty, ErrorText, LevelBadge, Skeleton, Stat, VerdictBadge } from "../components/ui";

interface Row {
  id: string; model: string; owner: string; region: string; synthetic: boolean; source: string; level: number | null;
  verdict: Verdict | null; score: number | null; issues: { category: string; severity: string; claim: string }[];
  summary: string | null; fit_for: string[]; model_source: string | null; analyzed_at: number | null;
  second_opinion: boolean | null; evidence_checked: number | null; evidence_bad: number | null; stale: boolean; cluster: string | null;
}
interface Resp {
  summary: { gpus: number; real: number; by_verdict: Record<string, number>; by_level: Record<string, number>;
    by_ai_model: Record<string, number>; top_issues: [string, number][]; avg_score: number; stale: number; second_opinion_disagrees: number };
  total: number; rows: Row[];
}
interface Job { id: string; total: number; done: number; failed: number; errors: string[]; status: string; model: string }

const modelName = (m: string | null) => !m || m === "unknown" ? "demo" : m === "mock" ? "demo" : m.includes("ember") ? "Muse Ember" : m.replace("openai/", "OpenAI ");
const clean = (t: string | null) => t ? t.replace(/^\[MOCK\]\s*/, "") : t;

export default function Reports() {
  const { user } = useAuth();
  const [scope, setScope] = useState<"mine" | "all">(user?.owner_ref ? "mine" : "all");
  const [f, setF] = useState({ real: scope === "mine", verdict: "", q: "" });
  const q = new URLSearchParams({ scope, real: String(f.real), verdict: f.verdict, q: f.q, limit: "300" });
  const { data, reload, error } = useApi<Resp>(`/api/reports?${q}`);
  const [job, setJob] = useState<Job | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const start = useAction(async () => setJob(await api<Job>("/api/owner/analyze-all", {})));
  useEffect(() => {
    if (!job || job.status === "finished") return;
    const t = setInterval(async () => {
      const j = await api<Job>(`/api/owner/jobs/${job.id}`);
      setJob(j);
      if (j.status === "finished") { clearInterval(t); reload(); }
    }, 1500);
    return () => clearInterval(t);
  }, [job, reload]);
  const s = data?.summary;
  return (
    <Page title="Reports" sub="Every GPU's health analysis in one place: what the AI found, which model wrote it, and how trustworthy the data is."
      actions={<div className="row">
        {user?.owner_ref && <div className="seg">{(["mine", "all"] as const).map(k => <button key={k} className={scope === k ? "on" : ""} onClick={() => setScope(k)}>{k === "mine" ? "My GPUs" : "Whole market"}</button>)}</div>}
        <a className="btn" href={`/api/reports/export?scope=${scope}&fmt=csv`}><Download size={14} />CSV</a>
        <a className="btn" href={`/api/reports/export?scope=${scope}&fmt=json`}><Download size={14} />JSON</a>
      </div>}>
      <ErrorText error={error} />
      {!s ? <Skeleton rows={4} /> : (
        <div className="grid g4">
          <Stat label="GPUs" value={s.gpus} hint={`${s.real} with real collector data`} icon={<FileBarChart size={14} />} />
          <Stat label="Average health" value={<Battery score={s.avg_score} />} hint={Object.entries(s.by_verdict).map(([k, v]) => `${v} ${k}`).join(" · ")} />
          <Stat label="Verified (L2 or higher)" value={Object.entries(s.by_level).filter(([k]) => /^L[234]/.test(k)).reduce((a, [, v]) => a + v, 0)}
            hint={Object.entries(s.by_level).sort().map(([k, v]) => `${k} ${v}`).join(" · ")} />
          <Stat label="AI reports" value={Object.entries(s.by_ai_model).filter(([k]) => k !== "mock" && k !== "unknown").reduce((a, [, v]) => a + v, 0)}
            hint={`${Object.entries(s.by_ai_model).map(([k, v]) => `${modelName(k)} ${v}`).join(" · ")} · ${s.stale} need re-analysis`} icon={<Bot size={14} />} />
        </div>
      )}
      {scope === "mine" && user?.owner_ref && (
        <Card title={<span className="row" style={{ gap: 8 }}><Bot size={16} />Analyze my GPUs</span>}>
          <div className="stack" style={{ gap: 10 }}>
            <div className="small muted">Runs the AI health analysis on every real GPU of yours that has no report yet, or has new collector data since its last report. Every number the AI cites is re-checked against the raw data. Muse Ember will take over this step for the final version.</div>
            <div className="row">
              <button className="btn primary" disabled={start.busy || job?.status === "running"} onClick={() => start.run()}>
                {job?.status === "running" ? <RefreshCw size={14} className="spin" /> : <Play size={14} />}{job?.status === "running" ? `Analyzing ${job.done + job.failed}/${job.total}…` : "Analyze what needs it"}</button>
              {job && <span className="small muted">{job.status === "finished" ? `Done: ${job.done} analyzed, ${job.failed} failed` : ""} · model {modelName(job.model)}</span>}
            </div>
            {job?.errors.length ? <Callout tone="warn">{job.errors.slice(0, 3).join(" · ")}</Callout> : null}
            <ErrorText error={start.error} />
          </div>
        </Card>
      )}
      {s && s.top_issues.length > 0 && (
        <Card title="Most common problems">
          <div className="row" style={{ gap: 8 }}>{s.top_issues.map(([k, v]) => <Badge key={k} tone="warn">{k.replace("_", " ")} · {v}</Badge>)}</div>
        </Card>
      )}
      <Card pad={false} title={<span className="row" style={{ gap: 10 }}>
        <select className="input" style={{ width: 170 }} value={f.verdict} onChange={e => setF({ ...f, verdict: e.target.value })}>
          <option value="">All verdicts</option><option value="failing,risky">Failing or risky</option><option value="watch">Watch</option>
          <option value="healthy">Healthy</option><option value="none">Not analyzed</option></select>
        <label className="check"><input type="checkbox" checked={f.real} onChange={e => setF({ ...f, real: e.target.checked })} />Real collector data only</label>
        <input className="input" style={{ width: 220 }} placeholder="Search id or summary" value={f.q} onChange={e => setF({ ...f, q: e.target.value })} />
      </span>} right={data && <span className="small muted">{data.rows.length} of {data.total}</span>}>
        {!data ? <div className="card-b"><Skeleton /></div> : data.rows.length === 0 ? <Empty title="No GPUs match" /> : (
          <div className="table-wrap" style={{ maxHeight: "calc(100vh - 360px)" }}><table className="tbl">
            <thead><tr><th>GPU</th><th>Data</th><th>Health</th><th>Verdict</th><th>AI analysis</th><th>Analyzed by</th><th>When</th></tr></thead>
            <tbody>{data.rows.map(r => (<Fragment key={r.id}>
              <tr key={r.id} className="clickable" onClick={() => setOpen(open === r.id ? null : r.id)}>
                <td><b>{r.model}</b><div className="mono faint small">{r.id}{r.cluster ? ` · ${r.cluster}` : ""}</div></td>
                <td><LevelBadge level={r.level} synthetic={r.synthetic} /></td>
                <td><Battery score={r.score} /></td>
                <td><VerdictBadge v={r.verdict} />{r.stale && <Badge tone="warn">new data</Badge>}</td>
                <td style={{ whiteSpace: "normal", minWidth: 280, maxWidth: 460 }} className="small">{clean(r.summary) ?? <span className="faint">Not analyzed yet</span>}</td>
                <td className="small">{modelName(r.model_source)}</td>
                <td className="small muted">{r.analyzed_at ? fmtTime(r.analyzed_at) : "–"}</td>
              </tr>
              {open === r.id && (
                <tr key={r.id + "-x"}><td colSpan={7} style={{ background: "var(--surface-2)", whiteSpace: "normal" }}>
                  <div className="stack" style={{ gap: 8 }}>
                    {r.issues.length ? r.issues.map((i, k) => <div key={k} className="small"><Badge tone={i.severity === "high" ? "bad" : i.severity === "med" ? "serious" : "warn"}>{i.category.replace("_", " ")}</Badge> {i.claim}</div>)
                      : <div className="small muted">No issues found.</div>}
                    <div className="small faint">Good for: {r.fit_for.join(", ") || "nothing"} · evidence checked {r.evidence_checked ?? 0}, removed {r.evidence_bad ?? 0}
                      {r.second_opinion === false ? " · second opinion disagrees" : ""} · owner {r.owner} · {r.region} · source {r.source}</div>
                    <div><Link to={`/?gpu=${r.id}`} className="btn sm">Open full report</Link></div>
                  </div>
                </td></tr>)}
            </Fragment>))}</tbody>
          </table></div>
        )}
      </Card>
    </Page>
  );
}
