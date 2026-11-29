import { useEffect } from "react";
import { Link } from "react-router-dom";
import { Activity, ArrowRight, BadgeCheck, Bell, Cpu, FileSignature, KeyRound, LockKeyhole, Network, ScanSearch, ShieldCheck, Upload } from "lucide-react";
import { fmtMoney } from "../lib/api";
import { useApi } from "../lib/hooks";
import { Sparkline } from "../components/charts";
import { Battery } from "../components/ui";

interface Rates { rows: { model: string; median: number; providers: number; change_12w_pct: number | null; series: number[]; as_of: string }[];
  source: { url: string; license: string } }

const LEVELS = [
  ["L1", "Signed", "The machine signs every reading with its own key. Edited data fails the check."],
  ["L2", "Consistent", "Readings, timing and counters agree with each other and with the GPU model."],
  ["L3", "Challenged", "The GPU solved a surprise math test only that class of GPU can finish in time."],
  ["L4", "Hardware-attested", "AMD, Intel and NVIDIA hardware prove the agent runs untouched in a protected VM."],
] as const;

export default function Landing() {
  const rates = useApi<Rates>("/api/market/prices?scope=demo");
  useEffect(() => { document.title = "GPUProof · Verified used GPUs"; }, []);
  const top = (rates.data?.rows ?? []).filter(r => /H100|A100 SXM|L40S|4090/.test(r.model)).slice(0, 4);
  return (
    <div className="landing">
      <section className="hero">
        <div className="hero-copy">
          <div className="eyebrow"><ShieldCheck size={14} />Verified used-GPU marketplace</div>
          <h1>Rent or buy used GPUs<br />with proof of their health.</h1>
          <p className="lede">Every GPU sends signed readings from its own hardware. An AI health report explains them, and code checks every number before you see it. Your agreement is measured from the same data.</p>
          <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
            <Link to="/market" className="btn primary lg">Browse GPUs<ArrowRight size={16} /></Link>
            <Link to="/login?mode=signup&role=owner&next=/owner" className="btn lg">List your GPU</Link>
          </div>
          <div className="small faint">Test mode: payments use Stripe test cards. No real money moves.</div>
        </div>
        <div className="hero-card" aria-label="Example health report">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div><div className="small faint">Example report</div><b>H100 SXM 80GB</b></div>
            <span className="badge good"><BadgeCheck size={12} />Verified L3</span>
          </div>
          <div className="row" style={{ gap: 12, margin: "14px 0" }}><Battery score={92} size="lg" /><div><b>Healthy</b><div className="small muted">Good for training and inference</div></div></div>
          {[["Signature chain", "6 batches, none missing"], ["Temperature", "peak 74.9 C, limit 88 C"], ["Memory errors", "0 uncorrected"], ["Surprise test", "passed, 4.6 TFLOPS"]].map(([k, v]) => (
            <div key={k} className="hc-row"><span className="ok-dot" />{k}<span className="faint">{v}</span></div>))}
          <div className="small faint" style={{ marginTop: 10 }}>Each number above links to the raw reading it came from.</div>
        </div>
      </section>

      {top.length > 0 && (
        <section className="lp-sec">
          <div className="lp-h"><h2>Real cloud rates, this week</h2><span className="small faint">On-demand median per GPU-hour, week of {top[0].as_of}</span></div>
          <div className="lp-rates">
            {top.map(r => (
              <Link key={r.model} to={`/market`} className="lp-rate">
                <div className="small muted">{r.model}</div>
                <div className="row" style={{ alignItems: "baseline", gap: 8 }}><b className="num" style={{ fontSize: 22 }}>{fmtMoney(r.median, true)}</b>
                  {r.change_12w_pct !== null && <span className={`small num ${r.change_12w_pct >= 0 ? "up" : "down"}`}>{r.change_12w_pct > 0 ? "+" : ""}{r.change_12w_pct}% 12w</span>}</div>
                <Sparkline values={r.series} w={180} h={26} />
                <div className="small faint">{r.providers} cloud providers</div>
              </Link>))}
          </div>
          <div className="small faint">Source: <a href={rates.data!.source.url} target="_blank" rel="noopener noreferrer">GetDeploying</a>, <a href={rates.data!.source.license} target="_blank" rel="noopener noreferrer">CC BY 4.0</a>. Advertised prices, for comparison.</div>
        </section>)}

      <section className="lp-sec lp-two">
        <div className="lp-col">
          <h2>Renting or buying</h2>
          <Step icon={<ScanSearch size={18} />} t="Pick a GPU you can check" d="See its health report, its trust level, and how its price compares with cloud rates." />
          <Step icon={<FileSignature size={18} />} t="Sign one agreement" d="Uptime, temperature and credits are filled in from the GPU's own data. Edit anything before you sign." />
          <Step icon={<KeyRound size={18} />} t="Log in with your own key" d="You add your SSH public key. The owner never gets a password from you, and you never get theirs." />
          <Step icon={<Bell size={18} />} t="Get told when something breaks" d="Downtime and overheating are measured, not argued about. Credits are worked out for you." />
        </div>
        <div className="lp-col">
          <h2>Listing your GPUs</h2>
          <Step icon={<Upload size={18} />} t="Install the agent" d="One Python file. It reads nvidia-smi, signs each batch, and sends it. No inbound ports." />
          <Step icon={<Activity size={18} />} t="Get a health report" d="The AI explains the data; code removes any claim the data does not back up." />
          <Step icon={<Network size={18} />} t="Set your rules" d="Your security rules always win. Renters can only open what you allow." />
          <Step icon={<Cpu size={18} />} t="Rent or sell, single GPUs or clusters" d="Group machines on one fabric into clusters, or pool GPUs with other owners." />
        </div>
      </section>

      <section className="lp-sec">
        <div className="lp-h"><h2>How much you can trust each listing</h2><span className="small faint">Shown on every GPU</span></div>
        <div className="lp-levels">
          {LEVELS.map(([l, n, d]) => (
            <div key={l} className="lp-level"><span className="lvl">{l}</span><b>{n}</b><div className="small muted">{d}</div></div>))}
        </div>
      </section>

      <section className="lp-sec lp-cta">
        <LockKeyhole size={22} />
        <div style={{ flex: 1, minWidth: 240 }}><h2 style={{ margin: 0 }}>Only real, owned machines are listed.</h2>
          <div className="muted">Cloud servers, Colab and Kaggle can't be resold, so they're kept out. Data-centre machines are checked by a person.</div></div>
        <Link to="/market" className="btn primary lg">Browse GPUs<ArrowRight size={16} /></Link>
      </section>
    </div>
  );
}

function Step({ icon, t, d }: { icon: React.ReactNode; t: string; d: string }) {
  return <div className="lp-step"><span className="lp-ico">{icon}</span><div><b>{t}</b><div className="small muted">{d}</div></div></div>;
}
