import { $, api, esc, nav } from "/static/common.js";

// Only follow same-site relative paths after login (no open redirect).
const nextUrl = () => {
  const n = new URLSearchParams(location.search).get("next") || "/dashboard";
  return /^\/[a-z]*$/.test(n) ? n : "/dashboard";
};

$("#login").onsubmit = async e => {
  e.preventDefault();
  try {
    await api("/api/auth/login", { username: $("#lu").value, password: $("#lp").value });
    location.href = nextUrl();
  } catch (err) { $("#lmsg").innerHTML = `<span class="err">${esc(err.message)}</span>`; }
};

$("#signup").onsubmit = async e => {
  e.preventDefault();
  try {
    await api("/api/auth/signup", { username: $("#su").value, password: $("#sp").value,
                                    role: $("#sr").value, accept_terms: $("#st").checked });
    location.href = $("#sr").value === "owner" ? "/owner" : "/dashboard";
  } catch (err) { $("#smsg").innerHTML = `<span class="err">${esc(err.message)}</span>`; }
};

nav("/login");
