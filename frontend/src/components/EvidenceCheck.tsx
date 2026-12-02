import { useRef, useState } from "react";
import { FileSearch, Upload } from "lucide-react";
import { api } from "../lib/api";
import { useAction } from "../lib/hooks";
import { Callout, ErrorText } from "./ui";

interface Claim {
  field: string; value: unknown; seen: string; found_by: "reader" | "skeptic";
  skeptic: "upheld" | "rejected" | "unsure"; skeptic_note: string;
  code_status: string; status: "confirmed" | "contradicted" | "unverifiable" | "misread";
  signed: unknown; why: string;
}
interface Result {
  verdict: "mismatch" | "consistent" | "nothing_checkable"; counts: Record<string, number>; kind: string; summary: string;
  claims: Claim[]; model: string; filename: string; note: string;
}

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
  const send = useAction(async (body: object) => setRes(await api<Result>(`/api/gpus/${gid}/evidence`, body)));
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
          <div className="small faint">{res.note} Read by {res.model}. Readings the skeptic rejected never count; a contradiction is shown only when the skeptic upheld the reading.</div>
        </div>
      )}
    </div>
  );
}
