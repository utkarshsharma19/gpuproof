import { $, api, badge, battery, esc, money, nav, requireLogin, when } from "/static/common.js";

const slaLink = s => s ? `<a href="/sla#${esc(s.id)}">${badge(s.status)}</a>` : "–";

async function renter(u) {
  const [rentals, slas] = await Promise.all([api("/api/rentals"), api("/api/slas")]);
  const spent = rentals.reduce((a, r) => a + r.total_usd, 0);
  const toSign = slas.filter(s => !s.renter_signed && s.status !== "active");
  $("#main").innerHTML = `<h1>Hi ${esc(u.username)}</h1>
  <div class="grid3">
    <div class="card"><h3>Rentals</h3><b style="font-size:24px">${rentals.length}</b></div>
    <div class="card"><h3>Total (mock)</h3><b style="font-size:24px" class="num">${money(spent)}</b></div>
    <div class="card"><h3>SLAs waiting for you</h3><b style="font-size:24px">${toSign.length}</b></div>
  </div>
  <div class="card"><h2>My rentals</h2>
    ${rentals.length ? `<table class="t"><tr><th>Rental</th><th>GPU</th><th>Health</th><th class="r">Hours</th><th class="r">Total</th><th>SLA</th><th>Started</th></tr>
    ${rentals.map(r => { const s = slas.find(x => x.rental === r.id);
      return `<tr><td>${esc(r.id)}</td><td>${esc(r.gpu)}</td><td>${battery(s?.health?.score)}</td><td class="r">${r.hours}</td>
      <td class="r num">${money(r.total_usd)}</td><td>${slaLink(r.sla)}</td><td class="note">${when(r.created)}</td></tr>`; }).join("")}</table>`
    : `<p class="note">No rentals yet. Find a GPU on the <a href="/">market</a>.</p>`}</div>`;
}

async function owner(u) {
  const [mine, rentals, slas] = await Promise.all([api("/api/owner/gpus"), api("/api/rentals"), api("/api/slas")]);
  const income = rentals.reduce((a, r) => a + r.total_usd, 0);
  const toSign = slas.filter(s => !s.owner_signed && s.status !== "active");
  const breach = slas.filter(s => s.last_check?.result?.status === "in_breach");
  $("#main").innerHTML = `<h1>Hi ${esc(u.username)} <span class="pill">${esc(u.owner_ref)}</span></h1>
  <div class="grid3">
    <div class="card"><h3>My GPUs</h3><b style="font-size:24px">${mine.gpus.length}</b> <span class="note">${mine.gpus.filter(g => !g.synthetic).length} with real telemetry</span></div>
    <div class="card"><h3>Rental income (mock)</h3><b style="font-size:24px" class="num">${money(income)}</b></div>
    <div class="card"><h3>SLAs</h3><b style="font-size:24px">${toSign.length}</b> to sign · <b>${breach.length}</b> in breach</div>
  </div>
  <div class="card"><h2>GPU health</h2>
    <table class="t"><tr><th>GPU</th><th>Model</th><th>Health</th><th>Verdict</th><th class="r">Rentals</th><th></th></tr>
    ${mine.gpus.map(g => `<tr><td>${esc(g.id)}</td><td>${esc(g.model)}</td><td>${battery(g.score)}</td><td>${badge(g.verdict)}</td>
      <td class="r">${g.rentals}</td><td><a href="/owner#${esc(g.id)}">Manage</a></td></tr>`).join("")}</table></div>
  <div class="card"><h2>Rentals of my GPUs</h2>
    ${rentals.length ? `<table class="t"><tr><th>Rental</th><th>GPU</th><th>Renter</th><th class="r">Total</th><th>SLA</th></tr>
    ${rentals.map(r => `<tr><td>${esc(r.id)}</td><td>${esc(r.gpu)}</td><td>${esc(r.renter)}</td><td class="r num">${money(r.total_usd)}</td><td>${slaLink(r.sla)}</td></tr>`).join("")}</table>`
    : `<p class="note">No rentals yet.</p>`}</div>`;
}

async function admin(u) {
  const [o, audit] = await Promise.all([api("/api/admin/overview"), api("/api/admin/audit")]);
  $("#main").innerHTML = `<h1>Admin</h1>
  <div class="grid3">
    ${[["Users", o.users], ["Rentals", o.rentals], ["Mock orders", o.orders], ["Active SLAs", o.slas_active],
       ["Rule changes", o.rule_changes], ["Second-opinion disagreements", o.second_opinion_disagreements]]
      .map(([k, v]) => `<div class="card"><h3>${k}</h3><b style="font-size:24px">${v}</b></div>`).join("")}
  </div>
  <div class="card"><h2>Model spend</h2><p class="num">$${o.spend.spent_usd.toFixed(4)} of $${o.spend.limit_usd.toFixed(2)} · ${o.spend.calls} calls · ${o.spend.live ? "live" : "model off (mock)"}</p></div>
  <div class="card"><h2>Audit log (latest 200)</h2>
    <table class="t"><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th></tr>
    ${audit.map(a => `<tr><td class="note">${when(a.time)}</td><td>${esc(a.username ?? "–")}</td><td>${esc(a.action)}</td>
      <td class="note" style="font-family:ui-monospace,Menlo,monospace">${esc(JSON.stringify(a.detail))}</td></tr>`).join("")}</table></div>`;
}

(async () => {
  await nav("/dashboard");
  const u = await requireLogin();
  if (!u) return;
  try { await ({ renter, owner, admin })[u.role](u); }
  catch (e) { $("#main").innerHTML = `<div class="card err">${esc(e.message)}</div>`; }
})();
