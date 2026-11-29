import { Check } from "lucide-react";
import type { GpuDetail, Report } from "../lib/api";
import { Battery, Callout, VerdictBadge } from "./ui";

const FIELDS = ["temp_avg", "temp_max", "power_avg", "util", "thr_thermal_min", "thr_power_min",
  "ecc_corr", "ecc_uncorr", "remapped_rows", "pcie_width", "pcie_replays"];

export function HealthSummary({ report }: { report: Report }) {
  return (
    <div className="verdict-box">
      <Battery score={report.score} size="lg" />
      <div className="stack" style={{ gap: 6 }}>
        <div className="row"><VerdictBadge v={report.verdict} />
          {report.model_source && <span className="tag" title="Which AI model wrote this report">{report.model_source === "ember" ? "Muse Ember" : report.model_source === "mock" ? "example analysis" : report.model_source.replace("openai/", "OpenAI ")}</span>}</div>
        <div className="small muted">Good for: {report.fit_for.length ? report.fit_for.join(", ") : "nothing — do not use for real work"}</div>
      </div>
    </div>
  );
}

export function HealthReport({ report, gpu }: { report: Report | null; gpu: GpuDetail }) {
  if (!report) return <Callout tone="info">No health report yet. {gpu.synthetic ? "" : "The owner can run a check from My GPUs."}</Callout>;
  const so = report.second_opinion;
  return (
    <div className="stack" style={{ gap: 14 }}>
      <HealthSummary report={report} />
      <p style={{ margin: 0, fontSize: 15 }}>{report.summary.replace(/^\[MOCK\]\s*/, "")}</p>
      {so && so.agree !== null && (
        <Callout tone={so.agree ? "good" : "warn"}>
          <b>Second opinion {so.agree ? "agrees" : `disagrees — suggests ${so.suggested_verdict}`}.</b> {so.reason}
        </Callout>
      )}
      {report.downgraded && <Callout tone="warn">The model called this worse, but none of its numbers matched the data, so code lowered the verdict to watch.</Callout>}
      {gpu.not_measured.length > 0 && <Callout tone="info">Not measured by this GPU's tools: {gpu.not_measured.join(", ")}. They are not judged.</Callout>}

      <div>
        <div className="section-title">Issues and checked evidence</div>
        {report.issues.length === 0 ? <div className="muted small">No problems found in the data.</div> : report.issues.map((i, k) => (
          <div className="issue" key={k}>
            <div className="row" style={{ gap: 8 }}>
              <b style={{ textTransform: "capitalize" }}>{i.category.replace("_", " ")}</b>
              <span className="tag">{i.severity}</span>
            </div>
            <div style={{ marginTop: 4 }}>{i.claim}</div>
            <div className="evidence">
              {i.evidence.map(e => {
                const ev = gpu.events.find(x => x.id === e.ref);
                return <span key={e.ref} title="Checked against the raw data by code"><Check size={12} />{ev ? `${ev.id}, day ${ev.day}: ${ev.msg}` : `${e.ref} = ${e.value}`}</span>;
              })}
            </div>
          </div>
        ))}
        <div className="faint small" style={{ marginTop: 10 }}>
          Every number was checked against the raw telemetry by code.{" "}
          {report.evidence_bad ? `${report.evidence_bad} of ${report.evidence_checked} cited values did not match and were removed.` : `All ${report.evidence_checked} cited values matched.`}
        </div>
      </div>
    </div>
  );
}

export function TelemetryTable({ gpu }: { gpu: GpuDetail }) {
  return (
    <details>
      <summary className="muted small" style={{ cursor: "pointer" }}>
        Raw data the report was checked against — {gpu.days.length} day(s), {gpu.events.length} events, {gpu.synthetic ? "synthetic" : `real (${gpu.collected?.samples} samples)`}
      </summary>
      <div className="table-wrap" style={{ marginTop: 10 }}>
        <table className="tbl mono">
          <thead><tr><th>day</th>{FIELDS.map(f => <th key={f} className="r">{f}</th>)}</tr></thead>
          <tbody>{gpu.days.map(d => <tr key={d.d}><td>d{d.d}</td>{FIELDS.map(f => <td key={f} className="r">{String(d[f])}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {gpu.events.map(e => <div key={e.id} className="small muted mono" style={{ marginTop: 6 }}>{e.id} · day {e.day} · {e.msg}</div>)}
    </details>
  );
}
