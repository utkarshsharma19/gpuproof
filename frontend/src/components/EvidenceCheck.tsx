import { useEffect, useRef, useState } from "react";
import { FileSearch, History, Upload } from "lucide-react";
import { api } from "../lib/api";
import { useAction } from "../lib/hooks";
import { Callout, ErrorText } from "./ui";

interface Claim {
  field: string; value: unknown; seen: string; found_by: "reader" | "skeptic";
  skeptic: "upheld" | "rejected" | "unsure"; skeptic_note: string;
  code_status: string; status: "confirmed" | "contradicted" | "unverifiable" | "misread";
  signed: unknown; why: string;
}
interface Change { field: string; from_version: number; before: unknown; after: unknown; flag: boolean; text: string }
interface Result {
  verdict: "mismatch" | "consistent" | "nothing_checkable"; counts: Record<string, number>; kind: string; summary: string;
  claims: Claim[]; model: string; filename: string; note: string; version?: number; history?: Change[]; history_summary?: string;
}
interface Version { id: string; version: number; time: number; filename: string; kind: string; verdict: string; counts: Record<string, number>;
  history?: Change[]; history_summary?: string }
interface Hist { versions: Version[]; reference: { spec: { memory_gb: number; max_power_w: number; pcie: string; source: string } | null; xid_source: string } }

const LABEL: Record<string, string> = {
  gpu_model: "Model", memory_gb: "Memory (GB)", temp_c: "Temperature (C)", power_w: "Power (W)", ecc_uncorrected: "Uncorrectable ECC",
  ecc_corrected: "Corrected ECC", remapped_rows: "Remapped rows", pcie_width: "PCIe width", xid: "Xid error", power_on_hours: "Power-on hours",
  driver: "Driver", serial: "Serial",
};
const TONE: Record<string, string> = { confirmed: "good", contradicted: "bad", unverifiable: "neutral", misread: "neutral" };
const TEXT: Record<string, string> = { confirmed: "matches", contradicted: "contradicts", unverifiable: "unchecked", misread: "misread" };

function fileToB64(f: File): Promise<string> {
  return new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(String(r.result).split(",")[1] ?? "");
    r.onerror = () => rej(new Error("Could not read the file."));
    r.readAsDataURL(f);
  });
}

/** Drop in anything: a seller's screenshot, photo, log or PDF, checked against this GPU's signed record. */
export function EvidenceCheck({ gid }: { gid: string }) {
  const [res, setRes] = useState<Result | null>(null);
  const [text, setText] = useState("");
  const [drag, setDrag] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const [hist, setHist] = useState<Hist | null>(null);
  const loadHist = () => api<Hist>(`/api/gpus/${gid}/evidence`).then(setHist).catch(() => {});
  useEffect(() => { loadHist(); }, [gid]); // eslint-disable-line
  const send = useAction(async (body: object) => { setRes(await api<Result>(`/api/gpus/${gid}/evidence`, body)); loadHist(); });
  const pick = async (f?: File | null) => {
    if (!f) return;
    if (f.size > 6_000_000) { send.setError("File is larger than 6 MB."); return; }
    setRes(null);
    send.run({ filename: f.name, mime: f.type || "text/plain", data_b64: await fileToB64(f) });
  };
  return (
    <div className="stack">
      <div className="small muted">Got a screenshot, a photo of a screen, an <span className="mono">nvidia-smi</span> or <span className="mono">dmesg</span> dump, or a PDF report from the seller?
        Muse Ember reads it, a second Ember pass tries to disprove every reading, and code compares what survives with this GPU's signed data.</div>
      <div className={`evidence-drop ${drag ? "on" : ""}`} onClick={() => input.current?.click()}
        onDragOver={e => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)}
        onDrop={e => { e.preventDefault(); setDrag(false); pick(e.dataTransfer.files?.[0]); }} role="button" tabIndex={0} aria-label="Upload a document">
        <Upload size={18} /><div><b>{send.busy ? "Reading and checking…" : "Drop a file here or click to choose"}</b>
          <div className="small faint">PNG, JPEG, WebP, PDF or a text log · up to 6 MB</div></div>
        <input ref={input} type="file" hidden accept="image/png,image/jpeg,image/webp,application/pdf,text/plain,.log,.txt" onChange={e => pick(e.target.files?.[0])} />
      </div>
      <div className="row">
        <textarea className="input mono" rows={2} style={{ flex: 1, minHeight: 0 }} placeholder="…or paste a log here" value={text} onChange={e => setText(e.target.value)} />
        <button className="btn" disabled={send.busy || !text.trim()} onClick={() => { setRes(null); send.run({ filename: "pasted.txt", mime: "text/plain", text }); }}>
          <FileSearch size={14} />Check text</button>
      </div>
      <ErrorText error={send.error} />
      {res && (
        <div className="stack">
          <Callout tone={res.verdict === "mismatch" ? "warn" : res.verdict === "consistent" ? "good" : "info"}>
            <b>{res.verdict === "mismatch" ? `Mismatch: ${res.counts.contradicted} claim${res.counts.contradicted > 1 ? "s" : ""} in this ${res.kind} contradict the signed data.`
              : res.verdict === "consistent" ? `Consistent: ${res.counts.confirmed} claims match the signed data.` : "Nothing in this document can be checked against the signed data."}</b>{" "}
            {res.summary}
          </Callout>
          <div className="table-wrap"><table className="tbl" style={{ tableLayout: "fixed", width: "100%" }}>
            <thead><tr><th style={{ width: "19%" }}>Claim</th><th style={{ width: "24%" }}>Document says</th><th style={{ width: "12%" }}>Skeptic</th><th style={{ width: "18%" }}>Signed data</th><th>Result (code)</th></tr></thead>
            <tbody>{res.claims.map((c, i) => (
              <tr key={i} style={c.status === "misread" ? { opacity: 0.5 } : undefined}>
                <td>{LABEL[c.field] ?? c.field}{c.found_by === "skeptic" && <span className="badge info" style={{ marginLeft: 6 }}>found by skeptic</span>}</td>
                <td className="mono small" title={c.seen} style={{ wordBreak: "break-word", whiteSpace: "normal" }}>{String(c.value)}</td>
                <td className="small" title={c.skeptic_note}>{c.skeptic}</td>
                <td className="mono small">{c.signed === null || c.signed === undefined ? "–" : Array.isArray(c.signed) ? c.signed.join(", ") : String(c.signed)}</td>
                <td><span className={`badge ${TONE[c.status]}`}>{TEXT[c.status]}</span>{c.why && c.status === "contradicted" && <div className="small muted" style={{ whiteSpace: "normal" }}>{c.why}</div>}</td>
              </tr>))}</tbody>
          </table></div>
          {!!res.history?.length && (
            <Callout tone={res.history.some(h => h.flag) ? "warn" : "info"}>
              <b>Version {res.version}: compared with earlier documents for this GPU.</b>{" "}
              {res.history_summary || res.history.map(h => h.text).join(". ")}
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>{res.history.map((h, i) => <li key={i} className="small">{h.flag ? "⚠ " : ""}{h.text}</li>)}</ul>
            </Callout>
          )}
          <div className="small faint">{res.note} Read by {res.model}. Readings the skeptic rejected never count; a contradiction is shown only when the skeptic upheld the reading.</div>
        </div>
      )}
      {hist && hist.versions.length > 0 && (
        <div className="stack" style={{ gap: 6 }}>
          <div className="section-title" style={{ margin: "6px 0 0" }}><History size={13} />Document history for this GPU · {hist.versions.length} version{hist.versions.length > 1 ? "s" : ""}</div>
          {hist.versions.map(v => (
            <div key={v.id} className="row small" style={{ justifyContent: "space-between", borderBottom: "1px solid var(--border)", paddingBottom: 6, flexWrap: "wrap" }}>
              <span><b>v{v.version}</b> · {v.kind} · <span className="mono">{v.filename}</span> · {new Date(v.time * 1000).toLocaleString()}</span>
              <span className="row" style={{ gap: 6 }}>
                {v.history?.some(h => h.flag) && <span className="badge warn">changed since v{Math.min(...v.history.filter(h => h.flag).map(h => h.from_version))}</span>}
                <span className={`badge ${v.verdict === "mismatch" ? "bad" : v.verdict === "consistent" ? "good" : "neutral"}`}>{v.verdict.replace("_", " ")}</span>
              </span>
            </div>))}
        </div>
      )}
      {hist?.reference.spec && <div className="small faint">Reference: NVIDIA spec for this model, {hist.reference.spec.memory_gb} GB, max {hist.reference.spec.max_power_w} W, PCIe {hist.reference.spec.pcie}
        (<a href={hist.reference.spec.source} target="_blank" rel="noreferrer">source</a>); Xid meanings from <a href={hist.reference.xid_source} target="_blank" rel="noreferrer">NVIDIA's Xid catalog</a>.</div>}
    </div>
  );
}
