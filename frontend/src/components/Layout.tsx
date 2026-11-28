import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Activity, Bell, Boxes, Sparkles, FileBarChart, FileSignature, FlaskConical, Handshake, LayoutDashboard, LogIn, LogOut, Scale, Server, ShieldCheck, Store, Timer, Users } from "lucide-react";
import { api, type Meta, type Spend } from "../lib/api";
import { useAuth } from "../lib/auth";

function SpendMeter() {
  const [s, setS] = useState<Spend | null>(null);
  useEffect(() => {
    const load = () => api<Spend>("/api/spend").then(setS).catch(() => {});
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);
  if (!s) return null;
  return (
    <div className="meter" title="Real Muse Ember spend for this project. The model runs only when live mode is on.">
      <span className={`dot ${s.live ? "live" : ""}`} />
      <span>Ember</span><b className="num" style={{ color: "var(--text)" }}>${s.spent_usd.toFixed(4)}</b>
      <span className="faint">/ ${s.limit_usd.toFixed(0)} · {s.live ? "live" : "off"}</span>
    </div>
  );
}

export function Shell() {
  const { user, logout } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  const [meta, setMeta] = useState<Meta | null>(null);
  useEffect(() => { api<Meta>("/api/meta").then(setMeta).catch(() => {}); }, []);
  const item = (to: string, label: string, Icon: typeof Store) => (
    <NavLink to={to} end={to === "/"} className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
      <Icon size={17} />{label}
    </NavLink>
  );
  return (
    <div className="shell">
      <aside className="sidebar">
        <Link to="/" className="logo" style={{ textDecoration: "none" }}><span className="logo-mark"><ShieldCheck size={17} /></span>GPUProof</Link>
        <div className="nav-section">Marketplace</div>
        {item("/", "GPUs", Store)}
        {item("/clusters", "Clusters", Boxes)}
        {item("/pools", "Pools", Users)}
        {item("/reports", "Reports", FileBarChart)}
        {user && <>
          <div className="nav-section">My activity</div>
          {item("/dashboard", "Dashboard", LayoutDashboard)}
          {item("/alerts", "Alerts", Bell)}
          {item("/rentals", "Rentals", Timer)}
          {item("/deals", "Deals", Handshake)}
          {item("/sla", "SLAs", FileSignature)}
        </>}
        {(user?.owner_ref || user?.role === "admin") && <>
          <div className="nav-section">Owner</div>
          {item("/owner", "My GPUs", Server)}
          {user?.owner_ref && item("/advisor", "AI advisor", Sparkles)}
        </>}
        {user?.role === "admin" && <>
          <div className="nav-section">Admin</div>
          {item("/admin", "Audit & spend", Activity)}
        </>}
        <div className="nav-section">About</div>
        {item("/legal", "Terms & privacy", Scale)}
        <div className="sidebar-foot">
          {user ? (
            <>
              <div className="user-chip">
                <span className="avatar">{user.username[0]?.toUpperCase()}</span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis" }}>{user.username}</div>
                  <div className="faint small"><span style={{ textTransform: "capitalize" }}>{user.role}</span>{user.owner_ref ? ` · ${user.owner_ref}` : ""}</div>
                </div>
              </div>
              <button className="btn ghost sm" onClick={async () => { await logout(); nav("/"); }}><LogOut size={14} />Log out</button>
            </>
          ) : (
            <Link to={`/login?next=${encodeURIComponent(loc.pathname)}`} className="btn primary" style={{ justifyContent: "center", textDecoration: "none" }}><LogIn size={15} />Log in</Link>
          )}
        </div>
      </aside>
      <div className="main">
        <div className={`notice ${meta?.report_source === "mock" ? "mock" : ""}`}>
          <FlaskConical size={14} />
          Prototype. Verified GPUs come from our signed collector; “demo listings” are synthetic. Market rates are real (GetDeploying, CC BY 4.0). Payments are Stripe test mode only: no real money moves.
        </div>
        <Outlet />
      </div>
    </div>
  );
}

export function Page({ title, sub, actions, children }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <>
      <header className="topbar">
        <div><h1>{title}</h1>{sub && <div className="sub">{sub}</div>}</div>
        <div className="actions">{actions}<AlertBell /><SpendMeter /></div>
      </header>
      <div className="content">{children}</div>
    </>
  );
}


function AlertBell() {
  const { user } = useAuth();
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!user) return;
    let alive = true;
    const tick = () => api<{ unread: number }>("/api/alerts?limit=1").then(r => alive && setN(r.unread)).catch(() => {});
    tick();
    const t = setInterval(tick, 15000);
    return () => { alive = false; clearInterval(t); };
  }, [user]);
  if (!user) return null;
  return (
    <Link to="/alerts" className="btn ghost sm bell" aria-label={n ? `${n} unread alerts` : "Alerts"} title="Alerts">
      <Bell size={16} />{n > 0 && <span className="bell-n">{n > 99 ? "99+" : n}</span>}
    </Link>
  );
}
