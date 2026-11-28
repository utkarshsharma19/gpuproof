// Shared helpers for every page. No inline scripts anywhere (strict CSP).
export const $ = s => document.querySelector(s);
export const $$ = s => [...document.querySelectorAll(s)];
export const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const money = (v, mode = "buy") => v == null ? "–" : mode === "rent" ? "$" + Number(v).toFixed(2) : "$" + Math.round(v).toLocaleString();
export const pct = v => (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%";
export const cls = v => v > 0 ? "up" : v < 0 ? "down" : "";
export const when = t => t ? new Date(t * 1000).toLocaleString() : "–";

export async function api(path, body) {
  const opts = { credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["content-type"] = "application/json";
    opts.headers["X-GPUProof"] = "1";  // CSRF guard: other sites cannot send this header
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(typeof j.detail === "string" ? j.detail : (j.detail?.[0]?.msg || r.statusText));
    e.status = r.status;
    throw e;
  }
  return j;
}

export const badge = (v, text) => v ? `<span class="badge b-${esc(v)}">${esc(text ?? v.replace("_", " "))}</span>` : `<span class="badge b-none">not scanned</span>`;

// Health as a battery: the fill and the number are the same health score (0-100).
export function battery(score, big = false) {
  if (score == null) return `<span class="battery"><span class="note">no report</span></span>`;
  const p = Math.max(0, Math.min(100, Math.round(score)));
  const c = p >= 75 ? "var(--healthy)" : p >= 50 ? "var(--watch)" : p >= 30 ? "var(--risky)" : "var(--failing)";
  const w = big ? 64 : 34, h = big ? 28 : 16, inner = w - 6;
  return `<span class="battery ${big ? "big" : ""}" title="Health ${p}%" role="img" aria-label="Health ${p} percent">
    <svg width="${w + 4}" height="${h}" viewBox="0 0 ${w + 4} ${h}" aria-hidden="true">
      <rect x="1" y="1" width="${w}" height="${h - 2}" rx="3" fill="none" stroke="#8f9ab0" stroke-width="1.5"/>
      <rect x="${w + 1}" y="${h / 2 - h / 6}" width="3" height="${h / 3}" rx="1" fill="#8f9ab0"/>
      <rect x="3" y="3" width="${(inner * p / 100).toFixed(1)}" height="${h - 6}" rx="2" fill="${c}"/>
    </svg><b class="num">${p}%</b></span>`;
}

let ME = null;
export async function me() {
  if (ME === null) ME = (await api("/api/me")).user;
  return ME;
}

export async function nav(active) {
  const u = await me().catch(() => null);
  const links = [["/", "Market"], ["/dashboard", "Dashboard", true], ["/owner", "My GPUs", "owner"],
                 ["/sla", "SLAs", true], ["/legal", "Terms"]];
  const show = links.filter(([, , need]) => !need || (u && (need === true || u.role === need || u.role === "admin")));
  const el = document.createElement("div");
  el.innerHTML = `<div class="banner" id="banner">Demo: the 2,000 market GPUs, their owners and prices are synthetic. GPUs marked "real" come from uploaded nvidia-smi / DCGM / sFlow logs. Nothing is bought, rented or applied to a real machine.</div>
  <nav class="top"><a class="brand" href="/">GPUProof</a>
    ${show.map(([h, t]) => `<a class="l ${h === active ? "on" : ""}" href="${h}">${t}</a>`).join("")}
    <div class="right"><span class="spend" id="spend"></span>
      ${u ? `<span>${esc(u.username)} <span class="pill">${esc(u.role)}</span></span><button id="logout">Log out</button>`
          : `<a href="/login">Log in</a>`}</div></nav>`;
  document.body.prepend(el);
  if (u) $("#logout").onclick = async () => { await api("/api/auth/logout", {}); location.href = "/"; };
  const meta = await api("/api/meta").catch(() => null);
  if (meta && meta.report_source === "mock") {
    $("#banner").classList.add("mock");
    $("#banner").textContent = "TEST MODE: health reports come from the offline mock, not Muse Ember. Market GPUs are synthetic. Not for the demo.";
  }
  const spend = async () => {
    try {
      const s = await api("/api/spend");
      $("#spend").innerHTML = `Ember spend <b class="num">$${s.spent_usd.toFixed(4)}</b> <span class="note">${s.live ? "live" : "model off (mock)"}</span>`;
    } catch {}
  };
  spend(); setInterval(spend, 5000);
  return u;
}

export async function requireLogin(roles) {
  const u = await me().catch(() => null);
  if (!u) { location.href = "/login?next=" + encodeURIComponent(location.pathname); return null; }
  if (roles && !roles.includes(u.role)) {
    document.body.insertAdjacentHTML("beforeend", `<div class="wrap"><div class="card">This page needs a ${roles.join(" or ")} account.</div></div>`);
    return null;
  }
  return u;
}

// Line chart: up to 4 series, one y-axis, legend + direct end labels + crosshair tooltip.
export function lineChart(host, { series, labels, xLabel = i => `Month ${i + 1}`, fmt = v => money(v) }) {
  const colors = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];
  const W = 760, H = 300, P = { l: 70, r: 150, t: 14, b: 30 };
  const all = series.flatMap(s => s.values);
  let lo = Math.min(0, ...all), hi = Math.max(...all);
  if (hi === lo) hi = lo + 1;
  const n = series[0].values.length;
  const x = i => P.l + (n === 1 ? 0 : i / (n - 1)) * (W - P.l - P.r);
  const y = v => P.t + (1 - (v - lo) / (hi - lo)) * (H - P.t - P.b);
  const ticks = 5, grid = [];
  for (let k = 0; k <= ticks; k++) {
    const v = lo + (hi - lo) * k / ticks;
    grid.push(`<line x1="${P.l}" x2="${W - P.r}" y1="${y(v)}" y2="${y(v)}" stroke="#232b3b"/>
      <text x="${P.l - 8}" y="${y(v) + 4}" fill="#8f9ab0" font-size="11" text-anchor="end">${fmt(v)}</text>`);
  }
  const zero = lo < 0 ? `<line x1="${P.l}" x2="${W - P.r}" y1="${y(0)}" y2="${y(0)}" stroke="#5b6578"/>` : "";
  const ends = series.map((s, i) => ({ i, y: y(s.values.at(-1)) })).sort((a, b) => a.y - b.y);
  for (let k = 1; k < ends.length; k++) if (ends[k].y - ends[k - 1].y < 14) ends[k].y = ends[k - 1].y + 14;
  const endY = Object.fromEntries(ends.map(e => [e.i, e.y]));
  host.style.position = "relative";
  host.innerHTML = `<div class="legend">${series.map((s, i) => `<span><i style="background:${colors[i]}"></i>${esc(s.name)}</span>`).join("")}</div>
  <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(labels || "chart")}">
    ${grid.join("")}${zero}
    ${series.map((s, i) => `<polyline fill="none" stroke="${colors[i]}" stroke-width="2" stroke-linejoin="round" points="${s.values.map((v, j) => `${x(j).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}"/>`).join("")}
    ${series.map((s, i) => `<text x="${W - P.r + 8}" y="${endY[i] + 4}" fill="#d9dfe9" font-size="12">${esc(s.name)} ${fmt(s.values.at(-1))}</text>`).join("")}
    <text x="${P.l}" y="${H - 8}" fill="#8f9ab0" font-size="11">${esc(xLabel(0))}</text>
    <text x="${W - P.r}" y="${H - 8}" fill="#8f9ab0" font-size="11" text-anchor="end">${esc(xLabel(n - 1))}</text>
    <line class="xh" x1="0" x2="0" y1="${P.t}" y2="${H - P.b}" stroke="#8f9ab0" stroke-dasharray="3 3" visibility="hidden"/>
    <rect x="${P.l}" y="${P.t}" width="${W - P.l - P.r}" height="${H - P.t - P.b}" fill="transparent" class="hit"/>
  </svg><div class="tip"></div>`;
  const svg = host.querySelector("svg"), tip = host.querySelector(".tip"), xh = host.querySelector(".xh");
  svg.querySelector(".hit").addEventListener("mousemove", ev => {
    const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
    const sp = pt.matrixTransform(svg.getScreenCTM().inverse());
    const i = Math.max(0, Math.min(n - 1, Math.round((sp.x - P.l) / (W - P.l - P.r) * (n - 1))));
    xh.setAttribute("x1", x(i)); xh.setAttribute("x2", x(i)); xh.setAttribute("visibility", "visible");
    tip.innerHTML = `<b>${esc(xLabel(i))}</b><br>` + series.map((s, k) => `<i style="display:inline-block;width:10px;height:3px;background:${colors[k]};vertical-align:middle"></i> ${esc(s.name)}: ${fmt(s.values[i])}`).join("<br>");
    tip.style.display = "block";
    const r = host.getBoundingClientRect();
    tip.style.left = Math.min(ev.clientX - r.left + 12, r.width - 200) + "px";
    tip.style.top = (ev.clientY - r.top + 12) + "px";
  });
  svg.querySelector(".hit").addEventListener("mouseleave", () => { tip.style.display = "none"; xh.setAttribute("visibility", "hidden"); });
}
