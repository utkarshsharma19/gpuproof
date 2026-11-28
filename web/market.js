import { $, $$, api, badge, battery, cls, esc, money, nav, pct } from "/static/common.js";

const st = { mode: "rent", sort: "health", dir: "desc", offset: 0, rows: [], total: 0, sel: null, user: null };
const COLS = [
  ["id", "GPU", "l"], ["model", "Model", "l"], ["verdict", "Health", "l"], ["health", "Battery", "l"],
  ["last", "Last", ""], ["change", "30d %", ""], ["high", "30d high", "hide-sm"], ["low", "30d low", "hide-sm"],
  [null, "30 days", ""], ["region", "Region", "l hide-sm"], ["age", "Age", "hide-sm"],
];

function spark(series, w = 110, h = 26) {
  const lo = Math.min(...series), hi = Math.max(...series), span = hi - lo || 1;
  const pts = series.map((v, i) => `${(i / (series.length - 1) * w).toFixed(1)},${(h - 2 - (v - lo) / span * (h - 4)).toFixed(1)}`).join(" ");
  const c = series.at(-1) >= series[0] ? "var(--up)" : "var(--down)";
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline fill="none" stroke="${c}" stroke-width="1.5" points="${pts}"/></svg>`;
}

function priceChart(series, mode, w = 610, h = 190) {
  const pad = { l: 66, r: 10, t: 12, b: 22 };
  const lo = Math.min(...series), hi = Math.max(...series), span = hi - lo || 1;
  const x = i => pad.l + i / (series.length - 1) * (w - pad.l - pad.r);
  const y = v => pad.t + (1 - (v - lo) / span) * (h - pad.t - pad.b);
  const c = series.at(-1) >= series[0] ? "var(--up)" : "var(--down)";
  const line = (v, label) => `<line x1="${pad.l}" x2="${w - pad.r}" y1="${y(v)}" y2="${y(v)}" stroke="#5b6578" stroke-dasharray="4 4"/>
    <text x="${pad.l - 6}" y="${y(v) + 4}" fill="#8f9ab0" font-size="11" text-anchor="end">${label} ${money(v, mode)}</text>`;
  return `<svg width="100%" viewBox="0 0 ${w} ${h}" role="img" aria-label="Simulated 30 day price">${line(hi, "H")}${line(lo, "L")}
    <polyline fill="none" stroke="${c}" stroke-width="2" points="${series.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}"/>
    <text x="${pad.l}" y="${h - 4}" fill="#8f9ab0" font-size="11">30 days ago</text>
    <text x="${w - pad.r}" y="${h - 4}" fill="#8f9ab0" font-size="11" text-anchor="end">today (simulated)</text></svg>`;
}

function head() {
  $("#thead").innerHTML = COLS.map(([k, label, c]) =>
    `<th class="${c} ${k === st.sort ? "sorted" : ""}" data-k="${k ?? ""}">${label}${k === st.sort ? (st.dir === "desc" ? " ▼" : " ▲") : ""}</th>`).join("");
}

async function load(append = false) {
  if (!append) st.offset = 0;
  const q = new URLSearchParams({ mode: st.mode, sort: st.sort, dir: st.dir, limit: 100, offset: st.offset,
    verdict: $("#f-verdict").value, fit_for: $("#f-fit").value, model: $("#f-model").value, real: $("#f-real").checked });
  const j = await api("/api/listings?" + q);
  st.rows = append ? st.rows.concat(j.rows) : j.rows;
  st.total = j.total;
  head();
  $("#rows").innerHTML = st.rows.map(r => `<tr data-id="${esc(r.id)}" class="${r.id === st.sel ? "sel" : ""}">
    <td class="l num">${esc(r.id)}${r.synthetic ? "" : '<span class="real">real</span>'}</td><td class="l">${esc(r.model)}</td>
    <td class="l">${badge(r.verdict)}${r.second_opinion_disagrees ? '<span class="flag" title="Second opinion disagrees">⚑</span>' : ""}</td>
    <td class="l">${battery(r.score)}</td>
    <td class="num">${money(r.price.last, st.mode)}</td>
    <td class="num ${cls(r.price.change_pct)}">${pct(r.price.change_pct)}</td>
    <td class="num hide-sm">${money(r.price.high, st.mode)}</td><td class="num hide-sm">${money(r.price.low, st.mode)}</td>
    <td>${spark(r.spark)}</td><td class="l hide-sm">${esc(r.region)}</td><td class="num hide-sm">${r.age_months} mo</td></tr>`).join("");
  $("#count").textContent = `${st.rows.length} of ${st.total} GPUs`;
  $("#more").hidden = st.rows.length >= st.total;
}

function report(rep, d) {
  if (!rep) return `<div class="sec"><h3>Health report</h3><p class="note">No health report yet.</p></div>`;
  const so = rep.second_opinion;
  const issues = rep.issues.length ? rep.issues.map(i => `<div class="issue">
      <div class="t">${esc(i.category.replace("_", " "))} <span class="sev">${esc(i.severity)}</span></div>
      <div>${esc(i.claim)}</div>
      <div class="ev">${i.evidence.map(e => {
        const ev = d.events.find(x => x.id === e.ref);
        return `<span title="Checked against the raw data">✓ ${esc(ev ? `${ev.id}, day ${ev.day}: ${ev.msg}` : `${e.ref} = ${e.value}`)}</span>`; }).join("")}</div></div>`).join("")
    : `<p class="note">No problems found in the data.</p>`;
  const sla = rep.sla || {};
  return `<div class="sec"><h3>Health report</h3>
    <div class="verdict">${badge(rep.verdict)}${battery(rep.score, true)}
      <span class="note">Good for: ${rep.fit_for.length ? esc(rep.fit_for.join(", ")) : "nothing; do not use for real work"}</span></div>
    <p class="summary">${esc(rep.summary)}</p>
    ${so ? `<div class="second ${so.agree ? "agree" : "dis"}"><b>Second opinion:</b> ${so.agree === null ? "not available" : so.agree ? "agrees" : "disagrees, suggests " + esc(so.suggested_verdict)}. ${esc(so.reason)}</div>` : ""}
    ${rep.downgraded ? `<p class="note">The model called this worse, but none of its numbers matched the data, so code lowered the verdict to watch.</p>` : ""}
    ${d.not_measured?.length ? `<p class="note">Not measured by this GPU's tools: ${esc(d.not_measured.join(", "))}.</p>` : ""}</div>
  <div class="sec"><h3>Issues and checked evidence</h3>${issues}
    <p class="note">Every number above was checked against the raw telemetry by code. ${rep.evidence_bad ? `${rep.evidence_bad} of ${rep.evidence_checked} cited values did not match and were removed.` : `All ${rep.evidence_checked} cited values matched.`}</p></div>
  <div class="sec"><h3>Listing SLA and warranty</h3>
    <p>${badge(sla.in_warranty ? "healthy" : "risky", sla.in_warranty ? "in warranty" : "out of warranty")}
      <span class="note">${d.age_months} months old, warranty ${sla.warranty_months ?? "?"} months (checked in code)</span></p>
    <div class="sla">${esc(d.sla_text)}</div></div>`;
}

function telemetry(d) {
  const f = ["temp_avg", "temp_max", "power_avg", "util", "thr_thermal_min", "thr_power_min", "ecc_corr", "ecc_uncorr", "remapped_rows", "pcie_width", "pcie_replays"];
  return `<div class="sec"><details><summary>Raw data the report was checked against (${d.days.length} day(s), ${d.events.length} events${d.synthetic ? ", synthetic" : ", real: " + esc(d.collected?.samples) + " samples"})</summary>
    <div style="overflow-x:auto"><table class="tel"><tr><th>day</th>${f.map(k => `<th>${k}</th>`).join("")}</tr>
    ${d.days.map(r => `<tr><td>d${r.d}</td>${f.map(k => `<td>${esc(r[k])}</td>`).join("")}</tr>`).join("")}</table></div>
    ${d.events.map(e => `<div class="note">${esc(e.id)} day ${e.day}: ${esc(e.msg)}</div>`).join("")}</details></div>`;
}

function actionBox(d, m, s) {
  if (!st.user) return `<p class="note"><a href="/login?next=/">Log in as a renter</a> to ${m === "rent" ? "rent" : "buy"}.</p>`;
  if (st.user.role !== "renter") return `<p class="note">Log in with a renter account to rent or buy. Owners manage GPUs on <a href="/owner">My GPUs</a>.</p>`;
  return `<div class="row">${m === "rent"
    ? `<input id="hours" type="number" min="1" max="2160" value="24" aria-label="hours" style="width:90px"> hours <button class="primary" id="rent">Rent this GPU</button>`
    : `<button class="primary" id="buy">Buy for ${money(s.last, "buy")}</button>`}</div>`;
}

async function openGpu(id) {
  st.sel = id;
  $$("tbody tr").forEach(tr => tr.classList.toggle("sel", tr.dataset.id === id));
  const d = await api("/api/gpus/" + encodeURIComponent(id));
  const m = st.mode, s = d.stats[m];
  $("#panel").innerHTML = `
    <div class="ph"><button class="x" id="close">Close</button>
      <h2>${esc(d.model)}</h2><div class="sub num">${esc(d.id)} · ${esc(d.listing.region)} · ${d.age_months} months old · ${Number(d.power_on_hours).toLocaleString()} hours on · owner ${esc(d.listing.owner)} · ${d.synthetic ? "synthetic" : "real telemetry"}</div>
      <div class="pricebig num"><b>${money(s.last, m)}${m === "rent" ? "<small class='note'>/hr</small>" : ""}</b>
        <span class="${cls(s.change_pct)}">${pct(s.change_pct)} 30d</span>${badge(d.report?.verdict)}</div></div>
    ${report(d.report, d)}
    <div class="sec"><h3>${m === "rent" ? "Rent" : "Buy"} (mock, no payment)</h3>${actionBox(d, m, s)}
      <div class="msg" id="actmsg"></div><div id="rules"></div></div>
    <div class="sec"><h3>Simulated price, 30 days</h3>${priceChart(d.series[m], m)}
      <div class="tiles num"><div class="tile"><small>Open</small><b>${money(s.open, m)}</b></div>
        <div class="tile"><small>High</small><b>${money(s.high, m)}</b></div>
        <div class="tile"><small>Low</small><b>${money(s.low, m)}</b></div>
        <div class="tile"><small>Health</small><b>${d.report?.score ?? "–"}%</b></div></div></div>
    ${telemetry(d)}`;
  $("#panel").classList.add("open");
  $("#panel").scrollTop = 0;
  $("#close").onclick = () => { $("#panel").classList.remove("open"); st.sel = null; };
  if ($("#buy")) $("#buy").onclick = async () => {
    try {
      const o = await api(`/api/gpus/${encodeURIComponent(id)}/buy`, {});
      $("#actmsg").textContent = `Order ${o.id} for ${money(o.price_usd, "buy")}. ${o.status}.`;
    } catch (e) { $("#actmsg").textContent = "Error: " + e.message; }
  };
  if ($("#rent")) $("#rent").onclick = async () => {
    try {
      const r = await api(`/api/gpus/${encodeURIComponent(id)}/rent`, { hours: +$("#hours").value || 24 });
      $("#actmsg").innerHTML = `Rental ${esc(r.id)}: ${r.hours} h at ${money(r.rate_per_hr, "rent")}/hr = ${money(r.total_usd, "buy")}. ${esc(r.status)}. An SLA draft was created: <a href="/sla#${esc(r.sla.id)}">review and sign it</a>.`;
      rulesPanel(r, d.renter_scope);
    } catch (e) { $("#actmsg").textContent = "Error: " + e.message; }
  };
}

export function renderPolicy(pol) {
  return `<h3 style="margin-top:14px">${pol.conflicts.length} conflict${pol.conflicts.length === 1 ? "" : "s"} with the owner's security rules</h3>
    ${pol.conflicts.map(c => `<div class="conflict">
      <div><b>Owner:</b> “${esc(c.rule_a.source_text)}” &nbsp; <b>Renter:</b> “${esc(c.rule_b.source_text)}”</div>
      <div style="margin-top:4px">${esc(c.explanation)}</div>
      <div class="fix">Fix (owner wins): ${esc(c.proposal_plain || c.proposal_text)}</div></div>`).join("")}
    <h3 style="margin-top:14px">Effective rules, top to bottom, first match wins</h3>
    <ol class="pol">${pol.rules.map(x => `<li>${esc(x.text)} <span class="o-${esc(x.origin.split(" ")[0])}">[${esc(x.origin)}]</span></li>`).join("")}</ol>
    <p class="note">${esc(pol.note)}</p>`;
}

function rulesPanel(r, scope) {
  $("#rules").innerHTML = `<div style="margin-top:14px">
    <h3>Your network rules for ${esc(r.id)}</h3>
    <p class="note">The owner's security rules are locked and always win. You can open only what the owner allows:
      inbound ${esc(scope.protocols.join("/").toUpperCase())} ports ${esc(scope.inbound_ports)}${scope.require_specific_source ? `, from a named network of /${scope.min_prefix} or smaller` : ""}${scope.renter_may_change_outbound ? "" : "; outbound changes are off"}. Blocking more is always allowed. Preview only.</p>
    <label class="f" for="t-renter">Rules in plain English</label>
    <textarea id="t-renter">Allow SSH from 203.0.113.0/24. Allow Jupyter port 8888 from 203.0.113.0/24. Allow port 3389 from anywhere.</textarea>
    <div class="row" style="margin-top:8px"><button class="primary" id="check">Check and apply</button><span class="msg" id="rmsg"></span></div>
    <div id="decisions"></div><div id="policy"></div></div>`;
  $("#check").onclick = async () => {
    const msg = $("#rmsg"); msg.textContent = "Reading rules…";
    try {
      const out = await api(`/api/rentals/${encodeURIComponent(r.id)}/rules`, { text: $("#t-renter").value });
      msg.textContent = `${out.summary.accepted} accepted, ${out.summary.narrowed} narrowed, ${out.summary.refused} refused`;
      $("#decisions").innerHTML = out.decisions.map(d => `<div class="decision">${badge(d.result)} “${esc(d.rule.source_text)}”
        <div class="note" style="margin-top:4px">${d.reasons.map(esc).join(" ")}</div></div>`).join("");
      $("#policy").innerHTML = renderPolicy(out.policy);
    } catch (e) { msg.innerHTML = `<span class="err">Error: ${esc(e.message)}</span>`; }
  };
}

$("#thead").onclick = e => {
  const k = e.target.closest("th")?.dataset.k;
  if (!k) return;
  if (st.sort === k) st.dir = st.dir === "desc" ? "asc" : "desc";
  else { st.sort = k; st.dir = ["id", "model", "region"].includes(k) ? "asc" : "desc"; }
  load();
};
$("#rows").onclick = e => { const tr = e.target.closest("tr"); if (tr) openGpu(tr.dataset.id); };
$("#more").onclick = () => { st.offset += 100; load(true); };
["#f-verdict", "#f-fit", "#f-model", "#f-real"].forEach(s => $(s).onchange = () => load());
$("#mode").onclick = e => {
  const m = e.target.dataset.m; if (!m) return;
  st.mode = m;
  $$("#mode button").forEach(b => b.classList.toggle("on", b.dataset.m === m));
  load(); if (st.sel) openGpu(st.sel);
};
document.addEventListener("keydown", e => { if (e.key === "Escape") { $("#panel").classList.remove("open"); st.sel = null; } });

(async () => {
  st.user = await nav("/");
  const meta = await api("/api/meta");
  $("#f-model").innerHTML += meta.models.map(m => `<option>${esc(m)}</option>`).join("");
  load();
})();
