import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ShieldCheck } from "lucide-react";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { ErrorText } from "../components/ui";

// Only same-site paths after login, so the page cannot be used as an open redirect.
const safeNext = (n: string | null) =>
  n && /^\/(?!\/)[A-Za-z0-9\/_.?=&%-]*$/.test(n) && !n.startsWith("/login") ? n : "/dashboard";

export default function Login() {
  const [params] = useSearchParams();
  const nav = useNavigate();
  const { refresh } = useAuth();
  const [mode, setMode] = useState<"login" | "signup">(params.get("mode") === "signup" ? "signup" : "login");
  const [f, setF] = useState({ username: "", password: "", role: params.get("role") === "owner" ? "owner" : "renter", accept: false });
  useEffect(() => { document.title = `${mode === "signup" ? "Create account" : "Log in"} · GPUProof`; }, [mode]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setError(null);
    try {
      if (mode === "login") await api("/api/auth/login", { username: f.username, password: f.password });
      else await api("/api/auth/signup", { username: f.username, password: f.password, role: f.role, accept_terms: f.accept });
      await refresh();
      nav(mode === "signup" && f.role === "owner" ? "/owner" : safeNext(params.get("next")));
    } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  };

  return (
    <div className="auth-wrap">
      <div style={{ width: "min(420px, 100%)" }}>
        <Link to="/" className="logo" style={{ justifyContent: "center", textDecoration: "none", paddingBottom: 22 }}>
          <span className="logo-mark"><ShieldCheck size={17} /></span>GPUProof
        </Link>
        {params.get("expired") && <div className="callout warn" style={{ marginBottom: 14 }}>Your session ended (sessions last 12 hours). Log in again to continue where you were.</div>}
        <form className="card" onSubmit={submit}>
          <div className="seg" style={{ display: "flex", margin: "16px 18px 0" }}>
            <button type="button" style={{ flex: 1 }} className={mode === "login" ? "on" : ""} onClick={() => setMode("login")}>Log in</button>
            <button type="button" style={{ flex: 1 }} className={mode === "signup" ? "on" : ""} onClick={() => setMode("signup")}>Create account</button>
          </div>
          <div className="card-b stack" style={{ gap: 14 }}>
            <label className="field"><span>Username</span>
              <input className="input" autoComplete="username" required value={f.username} onChange={e => setF({ ...f, username: e.target.value })} /></label>
            <label className="field"><span>Password</span>
              <input className="input" type="password" required minLength={mode === "signup" ? 10 : 1}
                autoComplete={mode === "login" ? "current-password" : "new-password"} value={f.password} onChange={e => setF({ ...f, password: e.target.value })} />
              {mode === "signup" && <span className="help">At least 10 characters.</span>}</label>
            {mode === "signup" && (
              <>
                <div className="field"><span>I want to</span>
                  <div className="seg" style={{ display: "flex" }}>
                    <button type="button" style={{ flex: 1 }} className={f.role === "renter" ? "on" : ""} onClick={() => setF({ ...f, role: "renter" })}>Rent or buy GPUs</button>
                    <button type="button" style={{ flex: 1 }} className={f.role === "owner" ? "on" : ""} onClick={() => setF({ ...f, role: "owner" })}>Lend my GPUs</button>
                  </div></div>
                <label className="check"><input type="checkbox" checked={f.accept} onChange={e => setF({ ...f, accept: e.target.checked })} />
                  <span>I accept the <Link to="/legal" target="_blank">terms, privacy notice and AI disclaimer</Link>.</span></label>
              </>
            )}
            <ErrorText error={error} />
            <button className="btn primary" style={{ justifyContent: "center", height: 38 }} disabled={busy || (mode === "signup" && !f.accept)}>
              {busy ? "One moment…" : mode === "login" ? "Log in" : "Create account"}</button>
          </div>
        </form>
        <p className="faint small" style={{ textAlign: "center", marginTop: 16 }}>
          Passwords are stored only as salted scrypt hashes. Sessions last 12 hours. Five wrong tries lock an account for 15 minutes.
        </p>
      </div>
    </div>
  );
}
