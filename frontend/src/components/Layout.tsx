import { Component, useEffect, useState, type ErrorInfo, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Activity, Bell, Boxes, Sparkles, FileBarChart, FileSignature, FlaskConical, Handshake, LayoutDashboard, LogIn, LogOut, Menu, RefreshCw, Scale, Server, ShieldCheck, Store, Timer, Users, X } from "lucide-react";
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
  const [, setMeta] = useState<Meta | null>(null);
  const [navOpen, setNavOpen] = useState(false);
  useEffect(() => { api<Meta>("/api/meta").then(setMeta).catch(() => {}); }, []);
  useEffect(() => { setNavOpen(false); window.scrollTo(0, 0); }, [loc.pathname]);
  const item = (to: string, label: string, Icon: typeof Store) => (
    <NavLink to={to} end={to === "/"} className={({ isActive }) => `nav-item ${isActive || (to === "/market" && loc.pathname === "/" && !!user) ? "active" : ""}`}>
      <Icon size={17} />{label}
    </NavLink>
  );
  return (
    <div className={`shell ${navOpen ? "nav-open" : ""}`}>
      <div className="mobile-bar">
        <button className="btn ghost sm" aria-label={navOpen ? "Close menu" : "Open menu"} aria-expanded={navOpen} onClick={() => setNavOpen(o => !o)}>{navOpen ? <X size={18} /> : <Menu size={18} />}</button>
        <Link to="/" className="logo" style={{ textDecoration: "none", padding: 0 }}><span className="logo-mark"><ShieldCheck size={17} /></span>GPUProof</Link>
      </div>
      {navOpen && <div className="nav-scrim" onClick={() => setNavOpen(false)} />}
      <aside className="sidebar" aria-label="Main navigation">
        <Link to="/" className="logo" style={{ textDecoration: "none" }}><span className="logo-mark"><ShieldCheck size={17} /></span>GPUProof</Link>
        <div className="nav-section">Marketplace</div>
        {item("/market", "GPUs", Store)}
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
        <div className="notice" role="note">
          <FlaskConical size={13} />
          <span><b>Test mode.</b> Payments use Stripe test cards, so no real money moves. Listings marked “demo” are sample data.</span>
        </div>
        <ErrorBoundary key={loc.pathname}><Outlet /></ErrorBoundary>
        <Footer />
      </div>
    </div>
  );
}

export function Page({ title, sub, actions, children, docTitle }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; children: ReactNode; docTitle?: string }) {
  const { user } = useAuth();
  const plain = docTitle ?? (typeof title === "string" ? title : "");
  useEffect(() => { document.title = plain ? `${plain} · GPUProof` : "GPUProof · Verified used GPUs"; }, [plain]);
  return (
    <>
      <header className="topbar">
        <div style={{ minWidth: 0 }}><h1>{title}</h1>{sub && <div className="sub">{sub}</div>}</div>
        <div className="actions">{actions}<AlertBell />{user?.role === "admin" && <SpendMeter />}</div>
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


function Footer() {
  return (
    <footer className="site-foot">
      <div className="row" style={{ gap: 18, flexWrap: "wrap" }}>
        <span className="row" style={{ gap: 8 }}><span className="logo-mark sm"><ShieldCheck size={12} /></span><b>GPUProof</b></span>
        <Link to="/legal">Terms &amp; privacy</Link>
        <Link to="/reports">Reports</Link>
        <Link to="/market">Market</Link>
      </div>
      <div className="small faint">Market rates: GetDeploying, CC BY 4.0. Network ownership: cloud providers' published ranges and IPtoASN (public domain). Health reports are information, not a warranty.</div>
    </footer>
  );
}

class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  componentDidCatch(error: Error, info: ErrorInfo) { console.error("Page crashed:", error, info.componentStack); }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="content" style={{ paddingTop: 48 }}>
        <div className="card"><div className="card-b stack" style={{ gap: 10, alignItems: "flex-start" }}>
          <h2 style={{ margin: 0 }}>Something went wrong on this page</h2>
          <div className="muted">Nothing was changed. Reload to try again; if it keeps happening, tell us what you clicked.</div>
          <div className="mono faint small">{this.state.error.message.slice(0, 200)}</div>
          <button className="btn primary" onClick={() => location.reload()}><RefreshCw size={14} />Reload</button>
        </div></div>
      </div>
    );
  }
}

export function NotFound() {
  return (
    <Page title="Page not found" sub="The link may be old, or the item was removed.">
      <div className="card"><div className="card-b stack" style={{ gap: 12, alignItems: "flex-start" }}>
        <div className="muted">Try one of these:</div>
        <div className="row"><Link className="btn primary" to="/market">Browse GPUs</Link><Link className="btn" to="/">Home</Link><Link className="btn" to="/dashboard">Dashboard</Link></div>
      </div></div>
    </Page>
  );
}
