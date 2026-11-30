import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { Check, Download, ExternalLink, FileText, Lightbulb, Maximize2, Plus, Trash2, X } from "lucide-react";
import { api, type Clause, type Sla, type Terms } from "../lib/api";
import { useApi } from "../lib/hooks";
import { Badge, ErrorText, Skeleton } from "./ui";

interface SecT { id: string; title: string; template: string; clause?: number }
interface Library {
  templates: Record<string, { label: string; who: string; min_level: number; set: Partial<Terms> }>;
  clauses: Record<string, { title: string; why: string; text: string; params: Record<string, string | number> }>;
  sections: { base: SecT[]; end: SecT[] };
}
interface Rec { id: string; level: "warn" | "info"; text: string; label: string; patch?: Partial<Terms> | null; add_clause?: string | null; data?: string | null }
interface Doc {
  recommendations: Rec[];
  compare: { provider: string; doc: string; date: string; url: string; uptime: number | null; vs: string | null }[];
  context: Record<string, string | number | boolean>;
}
type Ctx = Record<string, string | number | boolean>;

const UNITS: Record<string, { step?: number; min?: number; max?: number }> = { uptime_pct: { step: 0.1, min: 90, max: 100 } };
const fmt = (v: unknown) => typeof v === "number" ? String(+v.toFixed(3)) : String(v ?? "");

/** Build the ordered sections from local terms, so every keystroke shows in the document. */
function buildSections(L: Library, t: Terms) {
  const out: (SecT & { clause?: number })[] = [...L.sections.base];
  (t.clauses ?? []).forEach((c, i) => {
    const base = L.clauses[c.key] ?? L.clauses.custom;
    out.push({ id: `clause-${i}`, title: c.title || base.title, template: base.text.replace(/\{([a-z0-9_]+)\}/g, (_, p) => `{c${i}.${p}}`), clause: i });
  });
  return [...out, ...L.sections.end];
}

function tiersText(t: Terms) {
  const tiers = [...(t.credit_tiers ?? [])].sort((a, b) => b[0] - a[0]);
  return tiers.map(([below, credit], i) => `below ${fmt(below)}%${tiers[i + 1] ? ` (down to ${fmt(tiers[i + 1][0])}%)` : ""}: ${fmt(credit)}% credit`).join("; ") || "no uptime credits";
}

/* ---------------- preview card on the SLA page ---------------- */

export function SlaDocument({ s, onSaved }: { s: Sla; onSaved: (s: Sla) => void }) {
  const lib = useApi<Library>("/api/sla/library");
  const [open, setOpen] = useState(false);
  const [doc, setDoc] = useState<Doc | null>(null);
  useEffect(() => { api<Doc>(`/api/slas/${s.id}/document`).then(setDoc).catch(() => {}); }, [s.terms_hash, s.id]);
  if (!lib.data || !doc) return <div className="card"><div className="card-b"><Skeleton rows={4} /></div></div>;
  const L = lib.data, t = s.terms;
  const secs = buildSections(L, t);
  const tp = L.templates[t.template];
  return (
    <>
      <div className="card sla-preview-card">
        <button className="sla-thumb" onClick={() => setOpen(true)} aria-label="Open the agreement">
          <div className="thumb-page">
            <div className="thumb-kicker">GPUProof service level agreement</div>
            <div className="thumb-title">{s.gpu_model ?? s.gpu}</div>
            <div className="thumb-rule" />
            {secs.slice(0, 4).map((x, i) => (
              <div key={x.id} className="thumb-sec"><b>{i + 1}. {x.title}</b>
                <span>{fill(x.template, t, doc.context).slice(0, 150)}…</span></div>))}
          </div>
          <span className="thumb-open"><Maximize2 size={15} />Open agreement</span>
        </button>
        <div className="sla-summary">
          <div className="row" style={{ gap: 8 }}><FileText size={16} /><b>The agreement</b>{tp && <Badge tone="info">{tp.label}</Badge>}</div>
          <div className="sum-grid">
            <span className="faint">Uptime</span><b className="num">{fmt(t.uptime_pct)}%</b>
            <span className="faint">Credits</span><span className="small">{tiersText(t)}</span>
            <span className="faint">Credit cap</span><b className="num">{fmt(t.max_credit_pct)}%</b>
            <span className="faint">Temperature</span><b className="num">≤ {fmt(t.max_temp_c)} C</b>
            <span className="faint">Response</span><b className="num">{t.response_hours} h · fix in {t.replacement_hours} h</b>
            <span className="faint">Extra clauses</span><span className="small">{t.clauses.map(c => c.title || L.clauses[c.key]?.title).join(" · ") || "none"}</span>
          </div>
          {doc.recommendations.length > 0 && <div className="small" style={{ color: "var(--warn)" }}><Lightbulb size={13} style={{ verticalAlign: -2 }} /> {doc.recommendations.length} suggestion{doc.recommendations.length > 1 ? "s" : ""} for this GPU</div>}
          <div className="row" style={{ marginTop: "auto" }}>
            <button className="btn primary" onClick={() => setOpen(true)}><Maximize2 size={14} />{s.status === "active" ? "Read agreement" : "Open and edit"}</button>
            <a className="btn" href={`/api/slas/${s.id}/pdf`}><Download size={14} />PDF</a>
          </div>
        </div>
      </div>
      {open && <SlaViewer s={s} L={L} doc={doc} onClose={() => setOpen(false)} onSaved={x => { onSaved(x); }} />}
    </>
  );
}

function fill(template: string, t: Terms, ctx: Ctx) {
  return template.replace(/\{([a-z0-9_.]+)\}/g, (_, name: string) => {
    if (name.startsWith("ctx.")) return String(ctx[name.slice(4)] ?? "");
    if (name === "credit_tiers") return tiersText(t);
    const m = name.match(/^c(\d+)\.(.+)$/);
    if (m) return String(t.clauses[+m[1]]?.params[m[2]] ?? "");
    return fmt(t[name as keyof Terms]);
  });
}

/* ---------------- full-screen viewer with inline editing ---------------- */

function SlaViewer({ s, L, doc, onClose, onSaved }: { s: Sla; L: Library; doc: Doc; onClose: () => void; onSaved: (s: Sla) => void }) {
  const [t, setT] = useState<Terms>(s.terms);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [tiersOpen, setTiersOpen] = useState(false);
  const [recs, setRecs] = useState(doc.recommendations);
  const locked = s.status === "active";
  const dirty = JSON.stringify(t) !== JSON.stringify(s.terms);
  const secs = useMemo(() => buildSections(L, t), [L, t]);
  const used = new Set(t.clauses.map(c => c.key));
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape" && !dirty) onClose(); };
    addEventListener("keydown", k); document.body.style.overflow = "hidden";
    return () => { removeEventListener("keydown", k); document.body.style.overflow = ""; };
  }, [dirty, onClose]);

  const set = (p: Partial<Terms>) => setT(x => ({ ...x, ...p }));
  const setField = (name: string, v: string) => {
    const m = name.match(/^c(\d+)\.(.+)$/);
    if (m) {
      const i = +m[1], key = m[2];
      const def = (L.clauses[t.clauses[i].key] ?? L.clauses.custom).params[key];
      set({ clauses: t.clauses.map((c, j) => j === i ? { ...c, params: { ...c.params, [key]: typeof def === "number" ? Number(v) : v } } : c) });
    } else {
      const cur = t[name as keyof Terms];
      set({ [name]: typeof cur === "number" ? Number(v) : v } as Partial<Terms>);
    }
  };
  const addClause = (key: string) => {
    set({ clauses: [...t.clauses, { key, params: { ...L.clauses[key].params } } as Clause] }); setAdding(false);
    setTimeout(() => ref.current?.querySelector(`[data-sec="clause-${t.clauses.length}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 50);
  };
  const save = async () => {
    setBusy(true); setErr(null);
    try { const x = await api<Sla>(`/api/slas/${s.id}/terms`, { terms: t }); onSaved(x); setRecs((await api<Doc>(`/api/slas/${s.id}/document`)).recommendations); }
    catch (e) { setErr(String((e as Error).message)); } finally { setBusy(false); }
  };
  const apply = (r: Rec) => { if (r.patch) set(r.patch); if (r.add_clause) addClause(r.add_clause); setRecs(x => x.filter(y => y.id !== r.id)); };
  const [askClose, setAskClose] = useState(false);
  const close = () => (dirty ? setAskClose(true) : onClose());

  const renderTemplate = (tpl: string) => tpl.split(/(\{[a-z0-9_.]+\})/g).map((part, i) => {
    const m = part.match(/^\{([a-z0-9_.]+)\}$/);
    if (!m) return <Fragment key={i}>{part}</Fragment>;
    const name = m[1];
    if (name.startsWith("ctx.")) return <span key={i} className="fixed-val" title="Filled from the rental">{String(doc.context[name.slice(4)] ?? "")}</span>;
    if (name === "credit_tiers") return locked ? <span key={i}>{tiersText(t)}</span>
      : <span key={i} role="button" tabIndex={0} className="blank blank-btn" onClick={() => setTiersOpen(true)}
          onKeyDown={e => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), setTiersOpen(true))} title="Edit the credit table">{tiersText(t)}</span>;
    const cm = name.match(/^c(\d+)\.(.+)$/);
    const value = cm ? t.clauses[+cm[1]]?.params[cm[2]] : t[name as keyof Terms];
    if (locked) return <b key={i}>{fmt(value)}</b>;
    const isNum = typeof value === "number";
    const long = !isNum && String(value).length > 40;
    return long
      ? <textarea key={i} className="blank blank-long" value={String(value ?? "")} maxLength={600} rows={Math.max(1, Math.ceil(String(value).length / 80))}
          onChange={e => setField(name, e.target.value)} aria-label={name.replace(/_/g, " ")} />
      : <input key={i} className="blank" value={isNum ? fmt(value) : String(value ?? "")} type={isNum ? "number" : "text"} step={UNITS[name]?.step ?? 1}
          style={{ width: `${Math.max(2.5, fmt(value).length + 1.4)}ch` }} onChange={e => setField(name, e.target.value)} aria-label={name.replace(/_/g, " ")} />;
  });

  return (
    <div className="viewer" role="dialog" aria-modal="true" aria-label="Service level agreement">
      <div className="viewer-bar">
        <div className="row" style={{ gap: 10, minWidth: 0 }}>
          <FileText size={17} /><b className="ellipsis">SLA · {s.gpu_model ?? s.gpu}</b>
          <span className="faint small mono">{s.id}</span>
          {locked ? <Badge tone="good">signed by both · locked</Badge> : dirty ? <Badge tone="warn">unsaved</Badge> : <Badge tone="neutral">saved</Badge>}
        </div>
        {!locked && (
          <div className="seg viewer-tmpl" role="radiogroup" aria-label="Template">
            {Object.entries(L.templates).map(([k, tp]) => (
              <button key={k} role="radio" aria-checked={t.template === k} className={t.template === k ? "on" : ""}
                title={`${tp.who} · ${tp.set.uptime_pct}% uptime · needs L${tp.min_level}+`} onClick={() => set({ ...tp.set, template: k } as Partial<Terms>)}>{tp.label}</button>))}
          </div>)}
        <div className="row" style={{ gap: 8 }}>
          {!locked && <button className="btn sm" onClick={() => setAdding(a => !a)}><Plus size={14} />Add clause</button>}
          <a className={`btn sm ${dirty ? "disabled" : ""}`} href={dirty ? undefined : `/api/slas/${s.id}/pdf`} title={dirty ? "Save first" : "Download PDF"} aria-disabled={dirty}><Download size={14} />PDF</a>
          {!locked && <button className="btn sm primary" disabled={!dirty || busy} onClick={save}>{busy ? "Saving…" : "Save"}</button>}
          <button className="btn sm ghost" onClick={close} aria-label="Close"><X size={16} /></button>
        </div>
      </div>
      {adding && (
        <div className="clause-pop">
          {Object.entries(L.clauses).filter(([k]) => k === "custom" || !used.has(k)).map(([k, c]) => (
            <button key={k} className="clause-opt" onClick={() => addClause(k)}><b>{c.title}</b><span className="small muted">{c.why}</span></button>))}
        </div>)}
      {askClose && (
        <div className="clause-pop" style={{ right: 16, left: "auto", width: 320 }}>
          <b>Close without saving?</b><div className="small muted">Your changes to the agreement will be lost.</div>
          <div className="row"><button className="btn sm" onClick={() => setAskClose(false)}>Keep editing</button><button className="btn sm danger" onClick={onClose}>Discard and close</button></div>
        </div>)}
      <div className="viewer-body">
        <div className="viewer-pages" ref={ref}>
          <article className="page">
            <header className="page-h">
              <div className="paper-kicker">GPUProof service level agreement</div>
              <h1>{s.gpu_model ?? s.gpu}</h1>
              <div className="page-meta">{String(doc.context.owner)} (owner) and {String(doc.context.renter)} (renter) · {s.id} · {L.templates[t.template]?.label ?? "Custom"} terms</div>
            </header>
            {!locked && <div className="page-hint no-print">Click any highlighted value to change it. Grey values come from the rental.</div>}
            {secs.map((sec, i) => (
              <section key={sec.id} className="page-s" data-sec={sec.id}>
                <h2>{i + 1}.{" "}
                  {sec.clause !== undefined && !locked
                    ? <input className="blank blank-title" value={sec.title} maxLength={120} onChange={e => set({ clauses: t.clauses.map((c, j) => j === sec.clause ? { ...c, title: e.target.value } : c) })} aria-label="Clause title" />
                    : sec.title}
                  {sec.clause !== undefined && !locked && <button className="icon-btn" aria-label={`Remove ${sec.title}`} onClick={() => set({ clauses: t.clauses.filter((_, j) => j !== sec.clause) })}><Trash2 size={13} /></button>}
                </h2>
                <p>{renderTemplate(sec.template)}</p>
              </section>))}
            <section className="page-s sig">
              <h2>Signatures</h2>
              <div className="sig-grid">
                {([["Owner", String(doc.context.owner), s.owner_signed], ["Renter", String(doc.context.renter), s.renter_signed]] as const).map(([r, nm, at]) => (
                  <div key={r}><div className="sig-line">{at ? <span className="sig-mark">✓ signed in GPUProof</span> : ""}</div>
                    <div className="small"><b>{r}</b> · {nm}</div><div className="small faint">{at ? new Date(at * 1000).toLocaleString() : "not signed"}</div></div>))}
              </div>
              <div className="small faint" style={{ marginTop: 14 }}>Terms fingerprint {s.terms_hash.slice(0, 24)}… · Availability and health are measured from GPUProof's signed telemetry and alert records. Prototype; not legal advice.</div>
            </section>
          </article>
        </div>
        <aside className="viewer-side">
          <div className="side-h"><Lightbulb size={15} /><b>For this GPU</b></div>
          <div className="small faint">From this GPU's own signed data and alert history.</div>
          {recs.length === 0 ? <div className="small muted">Nothing to change: these terms fit this GPU's data.</div> : recs.map(r => (
            <div key={r.id} className={`rec ${r.level}`}>
              <div className="small">{r.text}</div>
              <div className="row" style={{ justifyContent: "space-between", marginTop: 6 }}>
                {r.data ? <span className="mono faint small">{r.data}</span> : <span />}
                {!locked && (r.patch || r.add_clause) ? <button className="btn sm" onClick={() => apply(r)}><Check size={12} />{r.label}</button> : <span className="small muted">{r.label}</span>}
              </div>
            </div>))}
          <details className="compare">
            <summary className="small"><b>How these terms compare</b></summary>
            <div className="stack" style={{ gap: 6, marginTop: 8 }}>
              {doc.compare.map(b => (
                <div key={b.provider} className="small">
                  <div className="row" style={{ justifyContent: "space-between" }}><a href={b.url} target="_blank" rel="noopener noreferrer">{b.provider} <ExternalLink size={10} /></a><span className="num">{b.uptime ? `${b.uptime}%` : "no SLA"}</span></div>
                  <div className="faint">{b.doc} · {b.date}{b.vs ? ` · yours: ${b.vs}` : ""}</div>
                </div>))}
              <div className="small faint">Published SLAs read 2026-11-28, for comparison only.</div>
            </div>
          </details>
          <ErrorText error={err} />
        </aside>
      </div>
      {tiersOpen && <div className="pop-scrim" onClick={() => setTiersOpen(false)} />}
      {tiersOpen && (
        <div className="tiers-pop" role="dialog" aria-label="Credit table">
          <div className="row" style={{ justifyContent: "space-between" }}><b>Credit table</b><button className="btn ghost sm" onClick={() => setTiersOpen(false)} aria-label="Close"><X size={14} /></button></div>
          <div className="small muted">When measured uptime falls below a line, the renter gets that credit on the fees for the period. The lowest line reached applies.</div>
          {t.credit_tiers.map(([below, credit], i) => (
            <div key={i} className="tier-row small">Uptime below
              <input className="input num tiny" type="number" step={0.1} value={below} onChange={e => set({ credit_tiers: t.credit_tiers.map((x, j) => j === i ? [Number(e.target.value), x[1]] : x) })} />% →
              <input className="input num tiny" type="number" value={credit} onChange={e => set({ credit_tiers: t.credit_tiers.map((x, j) => j === i ? [x[0], Number(e.target.value)] : x) })} />% credit
              <button className="btn ghost sm" aria-label="Remove tier" onClick={() => set({ credit_tiers: t.credit_tiers.filter((_, j) => j !== i) })}><X size={12} /></button>
            </div>))}
          <div className="row" style={{ justifyContent: "space-between", marginTop: 4 }}>
            {t.credit_tiers.length < 6 ? <button className="btn sm" onClick={() => set({ credit_tiers: [...t.credit_tiers, [90, 100]] })}><Plus size={12} />Add line</button> : <span />}
            <button className="btn sm primary" onClick={() => setTiersOpen(false)}>Done</button>
          </div>
        </div>)}
    </div>
  );
}
