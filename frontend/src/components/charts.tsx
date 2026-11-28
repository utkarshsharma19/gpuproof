import { useRef, useState } from "react";

export function Sparkline({ values, w = 110, h = 28 }: { values: number[]; w?: number; h?: number }) {
  const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * w).toFixed(1)},${(h - 3 - ((v - lo) / span) * (h - 6)).toFixed(1)}`).join(" ");
  const up = values[values.length - 1] >= values[0];
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden>
      <polyline fill="none" stroke={up ? "var(--up)" : "var(--down)"} strokeWidth={1.5} strokeLinejoin="round" points={pts} />
    </svg>
  );
}

export interface Series { name: string; values: number[] }
const COLORS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];

/**
 * Line chart: one y-axis, legend + direct end labels for identity, crosshair tooltip.
 * Up to 4 series (palette validated for the dark surface).
 */
export function LineChart({ series, fmt, xLabel, height = 300, ariaLabel, refLines = [] }: {
  series: Series[]; fmt: (v: number) => string; xLabel: (i: number) => string; height?: number;
  ariaLabel: string; refLines?: { value: number; label: string }[];
}) {
  const host = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ i: number; x: number; y: number } | null>(null);
  const W = 820, H = height, P = { l: 72, r: series.length > 1 ? 170 : 20, t: 12, b: 28 };
  const all = series.flatMap(s => s.values).concat(refLines.map(r => r.value));
  let lo = Math.min(...all), hi = Math.max(...all);
  if (series.length > 1) lo = Math.min(0, lo);
  if (hi === lo) hi = lo + 1;
  // Round the axis to "nice" steps (1, 2, 2.5, 5 x 10^n) so tick labels read cleanly.
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw || 1));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw) ?? raw;
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const n = series[0]?.values.length ?? 0;
  const x = (i: number) => P.l + (n <= 1 ? 0 : (i / (n - 1)) * (W - P.l - P.r));
  const y = (v: number) => P.t + (1 - (v - lo) / (hi - lo)) * (H - P.t - P.b);
  const ticks = Array.from({ length: Math.round((hi - lo) / step) + 1 }, (_, k) => lo + step * k);
  const ends = series.map((s, i) => ({ i, y: y(s.values[n - 1]) })).sort((a, b) => a.y - b.y);
  for (let k = 1; k < ends.length; k++) if (ends[k].y - ends[k - 1].y < 15) ends[k].y = ends[k - 1].y + 15;
  const endY = Object.fromEntries(ends.map(e => [e.i, e.y]));

  const onMove = (e: React.MouseEvent<SVGRectElement>) => {
    const svg = e.currentTarget.ownerSVGElement!;
    const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY;
    const sp = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    const i = Math.max(0, Math.min(n - 1, Math.round(((sp.x - P.l) / (W - P.l - P.r)) * (n - 1))));
    const r = host.current!.getBoundingClientRect();
    setHover({ i, x: Math.min(e.clientX - r.left + 14, r.width - 210), y: e.clientY - r.top + 14 });
  };

  return (
    <div ref={host} style={{ position: "relative" }}>
      {series.length > 1 && (
        <div className="chart-legend">{series.map((s, i) => <span key={s.name}><i style={{ background: COLORS[i] }} />{s.name}</span>)}</div>
      )}
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={ariaLabel}>
        {ticks.map(v => (
          <g key={v}>
            <line x1={P.l} x2={W - P.r} y1={y(v)} y2={y(v)} stroke="var(--border)" />
            <text x={P.l - 10} y={y(v) + 4} fill="var(--text-3)" fontSize={11} textAnchor="end">{fmt(v)}</text>
          </g>
        ))}
        {lo < 0 && <line x1={P.l} x2={W - P.r} y1={y(0)} y2={y(0)} stroke="var(--border-strong)" />}
        {refLines.map(r => (
          <g key={r.label}>
            <line x1={P.l} x2={W - P.r} y1={y(r.value)} y2={y(r.value)} stroke="var(--text-3)" strokeDasharray="4 4" />
            <text x={W - P.r - 4} y={y(r.value) - 5} fill="var(--text-2)" fontSize={11} textAnchor="end">{r.label} {fmt(r.value)}</text>
          </g>
        ))}
        {series.map((s, i) => (
          <polyline key={s.name} fill="none" stroke={series.length === 1 ? (s.values[n - 1] >= s.values[0] ? "var(--up)" : "var(--down)") : COLORS[i]}
            strokeWidth={2} strokeLinejoin="round" strokeLinecap="round"
            points={s.values.map((v, j) => `${x(j).toFixed(1)},${y(v).toFixed(1)}`).join(" ")} />
        ))}
        {series.length > 1 && series.map((s, i) => (
          <text key={s.name} x={W - P.r + 10} y={endY[i] + 4} fill="var(--text)" fontSize={12}>
            {s.name} <tspan fill="var(--text-2)">{fmt(s.values[n - 1])}</tspan>
          </text>
        ))}
        <text x={P.l} y={H - 8} fill="var(--text-3)" fontSize={11}>{xLabel(0)}</text>
        <text x={W - P.r} y={H - 8} fill="var(--text-3)" fontSize={11} textAnchor="end">{xLabel(n - 1)}</text>
        {hover && <line x1={x(hover.i)} x2={x(hover.i)} y1={P.t} y2={H - P.b} stroke="var(--text-3)" strokeDasharray="3 3" />}
        {hover && series.map((s, k) => (
          <circle key={s.name} cx={x(hover.i)} cy={y(s.values[hover.i])} r={4.5} fill={series.length === 1 ? "var(--text)" : COLORS[k]} stroke="var(--surface-1)" strokeWidth={2} />
        ))}
        <rect x={P.l} y={P.t} width={W - P.l - P.r} height={H - P.t - P.b} fill="transparent" onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      </svg>
      {hover && (
        <div className="chart-tip" style={{ left: hover.x, top: hover.y }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>{xLabel(hover.i)}</div>
          {series.map((s, k) => (
            <div key={s.name} className="num">
              {series.length > 1 && <i style={{ display: "inline-block", width: 10, height: 3, background: COLORS[k], verticalAlign: "middle", marginRight: 6 }} />}
              {series.length > 1 ? `${s.name}: ` : ""}{fmt(s.values[hover.i])}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
