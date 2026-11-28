import { useState } from "react";
import { Lock, ShieldCheck, Wand2 } from "lucide-react";
import { api, type Decision, type Policy, type Scope } from "../lib/api";
import { useAction } from "../lib/hooks";
import { Callout, ErrorText, StatusBadge } from "./ui";

export function scopeText(s: Scope) {
  return `inbound ${s.protocols.join("/").toUpperCase()} on ports ${s.inbound_ports}` +
    (s.require_specific_source ? `, only from a named network of /${s.min_prefix} or smaller` : ", from anywhere") +
    (s.renter_may_change_outbound ? "; outbound rules allowed" : "; outbound is owner-only");
}

const ORIGIN_TONE: Record<string, string> = { owner: "var(--accent)", renter: "#b79cff", default: "var(--text-3)" };

export function PolicyView({ policy }: { policy: Policy }) {
  return (
    <div className="stack" style={{ gap: 14 }}>
      {policy.conflicts.length > 0 && (
        <div>
          <div className="section-title">{policy.conflicts.length} conflict{policy.conflicts.length > 1 ? "s" : ""} with owner security rules</div>
          <div className="stack" style={{ gap: 8 }}>
            {policy.conflicts.map((c, i) => (
              <div key={i} className="callout warn" style={{ display: "block" }}>
                <div className="small"><b>Owner:</b> “{c.rule_a.source_text}” · <b>Renter:</b> “{c.rule_b.source_text}”</div>
                <div style={{ marginTop: 6 }}>{c.explanation}</div>
                <div style={{ marginTop: 6, color: "var(--good)" }}><Wand2 size={13} style={{ verticalAlign: -2 }} /> Fix (owner wins): {c.proposal_plain || c.proposal_text}</div>
              </div>
            ))}
          </div>
        </div>
      )}
      <div>
        <div className="section-title">Effective rules · first match wins</div>
        <ol style={{ margin: 0, paddingLeft: 22 }} className="small">
          {policy.rules.map((r, i) => (
            <li key={i} style={{ marginBottom: 5 }}>
              {r.text} <span style={{ color: ORIGIN_TONE[r.origin.split(" ")[0]] ?? "var(--text-3)", fontWeight: 600 }}>· {r.origin}</span>
            </li>
          ))}
        </ol>
        <div className="faint small" style={{ marginTop: 8 }}>{policy.note}</div>
      </div>
    </div>
  );
}

/** Renter tier: plain English in, each rule accepted / narrowed / refused against the owner's scope. */
export function RenterRules({ rentalId, scope, initialText = "" }: { rentalId: string; scope: Scope; initialText?: string }) {
  const [text, setText] = useState(initialText || "Allow SSH from 203.0.113.0/24. Allow Jupyter port 8888 from 203.0.113.0/24. Allow port 3389 from anywhere.");
  const [out, setOut] = useState<{ decisions: Decision[]; summary: Record<string, number>; policy: Policy } | null>(null);
  const submit = useAction(async () => setOut(await api(`/api/rentals/${encodeURIComponent(rentalId)}/rules`, { text })));
  return (
    <div className="stack" style={{ gap: 12 }}>
      <Callout tone="info">
        <Lock size={12} style={{ verticalAlign: -1 }} /> The owner's security rules are locked and always win. You may open {scopeText(scope)}. Blocking more is always allowed. Preview only — nothing touches a real machine.
      </Callout>
      <label className="field"><span>Your rules, in plain English</span>
        <textarea className="input" value={text} onChange={e => setText(e.target.value)} maxLength={1500} /></label>
      <div className="row">
        <button className="btn primary" disabled={submit.busy || !text.trim()} onClick={() => submit.run()}><ShieldCheck size={15} />{submit.busy ? "Checking…" : "Check and apply"}</button>
        {out && <span className="small muted">{out.summary.accepted} accepted · {out.summary.narrowed} narrowed · {out.summary.refused} refused</span>}
      </div>
      <ErrorText error={submit.error} />
      {out && (
        <>
          <div className="stack" style={{ gap: 8 }}>
            {out.decisions.map((d, i) => (
              <div key={i} className="issue">
                <div className="row" style={{ gap: 8 }}><StatusBadge s={d.result} /><span>“{d.rule.source_text}”</span></div>
                <div className="small muted" style={{ marginTop: 6 }}>{d.reasons.join(" ")}</div>
              </div>
            ))}
          </div>
          <PolicyView policy={out.policy} />
        </>
      )}
    </div>
  );
}
